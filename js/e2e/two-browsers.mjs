// Two real browsers in one room: audio really travels between them through the SFU.
//
//   docker compose up -d            # or any running Voxwire
//   cd js && npm i --no-save playwright && npx playwright install chromium
//   VOXWIRE_URL=http://localhost:8000 VOXWIRE_API_KEY=... node e2e/two-browsers.mjs
//
// The browser recipe that captures a (fake) microphone headless: full Chromium (channel 'chromium',
// not the default headless shell, which has no capture), the 'microphone' permission granted through
// Playwright (it ignores --use-fake-ui-for-media-stream), and --use-fake-device-for-media-stream (a beep).
import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import { chromium } from 'playwright';

const API = process.env.VOXWIRE_URL || 'http://localhost:8000';
const KEY = process.env.VOXWIRE_API_KEY || '';
const sleep = ms => new Promise(r => setTimeout(r, ms));
let failures = 0;
const check = (ok, what) => { console.log(`${ok ? 'PASS' : 'FAIL'}  ${what}`); if (!ok) failures++; };

async function api(method, path, body) {
  const r = await fetch(API + path, {
    method, body: body && JSON.stringify(body),
    headers: { 'content-type': 'application/json', ...(KEY && { authorization: `Bearer ${KEY}` }) },
  });
  if (!r.ok) throw new Error(`${method} ${path} -> ${r.status} ${await r.text()}`);
  return r.json();
}

// Serve the SDK source to the pages.
const src = new URL('../src/', import.meta.url);
const http = createServer(async (req, res) => {
  if (req.url === '/') return res.end('<!doctype html><title>voxwire e2e</title>');
  try {
    const body = await readFile(new URL(`.${req.url}`, src));
    res.writeHead(200, { 'content-type': 'text/javascript' }).end(body);
  } catch { res.writeHead(404).end(); }
}).listen(0);
const PAGE = `http://localhost:${http.address().port}/`;

const browser = await chromium.launch({ channel: 'chromium', args: ['--use-fake-device-for-media-stream'] });

async function person(rid, identity, { mic = true, ...joinOpts } = {}) {
  const ctx = await browser.newContext({ permissions: mic ? ['microphone'] : [] });
  const page = await ctx.newPage();
  page.on('pageerror', e => console.log(`[${identity}] ${e.message}`));
  await page.goto(PAGE);
  const { token } = await api('POST', `/api/room/${rid}/token`, { identity });
  await page.evaluate(async ({ url, token, joinOpts }) => {
    const { joinRoom } = await import('/index.js');
    window.room = await joinRoom(url, { token, ...joinOpts });
    // listeners attached after joinRoom resolved: earlier tracks and failures are replayed to them
    window.tracks = [];
    window.room.on('track', t => window.tracks.push(t));
    window.room.on('local_audio_failed', e => { window.micFailure = e.reason; });
  }, { url: `${API.replace(/^http/, 'ws')}/ws/room/${rid}`, token, joinOpts });
  return page;
}

// Loudness (0..255) of the audio this page receives from `identity`.
const loudness = (page, identity) => page.evaluate(async identity => {
  const t = window.tracks.find(t => t.identity === identity && t.kind === 'audio');
  if (!t) return 0;
  const stream = new MediaStream([t.track]);
  const el = new Audio(); el.muted = true; el.srcObject = stream; el.play().catch(() => {}); // Chrome needs a sink
  const ctx = new AudioContext();
  const an = ctx.createAnalyser();
  ctx.createMediaStreamSource(stream).connect(an);
  const buf = new Uint8Array(an.frequencyBinCount);
  let peak = 0;
  for (let i = 0; i < 20; i++) {
    await new Promise(r => setTimeout(r, 100));
    an.getByteFrequencyData(buf);
    peak = Math.max(peak, ...buf);
  }
  ctx.close();
  return peak;
}, identity);

async function waitFor(fn, ms = 10000) {
  for (const end = Date.now() + ms; Date.now() < end; await sleep(250)) if (await fn()) return true;
  return false;
}

let rid;
try {
  rid = (await api('POST', '/api/room', { key: `e2e-${Date.now()}` })).room_id;
  const a = await person(rid, 'alice');
  const b = await person(rid, 'bob', { playAudio: true });
  check(await waitFor(() => b.evaluate(() => window.tracks.some(t => t.identity === 'alice'))), 'bob gets alice\'s track');
  check(await loudness(b, 'alice') > 50, 'alice\'s microphone is audible to bob');
  check(await waitFor(() => a.evaluate(() => window.tracks.some(t => t.identity === 'bob'))), 'alice gets bob\'s track');
  check(await loudness(a, 'bob') > 50, 'bob\'s microphone is audible to alice');
  await b.evaluate(() => { window.room.setVolume('alice', 0.2); window.room.setPosition('alice', { x: 5, y: 0 }); });

  const media = await waitFor(async () => (await api('GET', `/api/room/${rid}`)).participants
    .every(p => p.media.pub?.ice === 'connected' && p.media.sub?.ice === 'connected'));
  check(media, 'GET /api/room shows both connections of both people connected');

  const c = await person(rid, 'carol', { mic: false });
  check(await c.evaluate(() => window.micFailure) === 'mic_denied', 'a blocked microphone is reported as mic_denied');
  check(await waitFor(() => c.evaluate(() => window.tracks.length >= 2)), 'and carol still hears the room');
} catch (e) {
  console.error(e);
  failures++;
} finally {
  if (rid) await api('DELETE', `/api/room/${rid}`).catch(() => {});
  await browser.close();
  http.close();
}
console.log(failures ? `${failures} failed` : 'all passed');
process.exit(failures ? 1 : 0);
