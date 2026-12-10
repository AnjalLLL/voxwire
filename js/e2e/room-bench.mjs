// Room load test: bot participants publish a real (fake-device) microphone through the real SFU.
//
//   cd js && npm i --no-save playwright && npx playwright install chromium
//   VOXWIRE_URL=http://localhost:8000 VOXWIRE_API_KEY=... node e2e/room-bench.mjs --rooms 4 --people 25 --seconds 60
//
// Each bot is a browser context in one headless Chromium (the recipe from two-browsers.mjs), so the
// machine running the bots usually runs out of CPU before a single SFU does: watch the SFU with
// `docker stats` and split bots over several machines for big runs. --speakers limits how many publish.
import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import { parseArgs } from 'node:util';
import { chromium } from 'playwright';

const { values: arg } = parseArgs({
  options: {
    rooms: { type: 'string', default: '2' },
    people: { type: 'string', default: '5' },
    speakers: { type: 'string' }, // per room; default everyone
    seconds: { type: 'string', default: '30' },
  },
});
const ROOMS = +arg.rooms, PEOPLE = +arg.people, SECONDS = +arg.seconds;
const SPEAKERS = arg.speakers === undefined ? PEOPLE : +arg.speakers;
const API = process.env.VOXWIRE_URL || 'http://localhost:8000';
const KEY = process.env.VOXWIRE_API_KEY || '';
const sleep = ms => new Promise(r => setTimeout(r, ms));
const pct = (xs, p) => xs.length ? [...xs].sort((a, b) => a - b)[Math.min(xs.length - 1, Math.floor(p * xs.length))] : NaN;

async function api(method, path, body) {
  const r = await fetch(API + path, {
    method, body: body && JSON.stringify(body),
    headers: { 'content-type': 'application/json', ...(KEY && { authorization: `Bearer ${KEY}` }) },
  });
  if (!r.ok) throw new Error(`${method} ${path} -> ${r.status} ${await r.text()}`);
  return method === 'GET' && path === '/metrics' ? r.text() : r.json();
}

const src = new URL('../src/', import.meta.url);
const http = createServer(async (req, res) => {
  if (req.url === '/') return res.end('<!doctype html><title>voxwire bench</title>');
  try {
    const body = await readFile(new URL(`.${req.url}`, src));
    res.writeHead(200, { 'content-type': 'text/javascript' }).end(body);
  } catch { res.writeHead(404).end(); }
}).listen(0);
const PAGE = `http://localhost:${http.address().port}/`;
const browser = await chromium.launch({ channel: 'chromium', args: ['--use-fake-device-for-media-stream'] });

async function bot(rid, identity, speaks) {
  const ctx = await browser.newContext({ permissions: ['microphone'] });
  const page = await ctx.newPage();
  await page.goto(PAGE);
  const { token } = await api('POST', `/api/room/${rid}/token`, { identity, can_publish: speaks });
  const ms = await page.evaluate(async ({ url, token }) => {
    const { joinRoom } = await import('/index.js');
    const t0 = performance.now();
    window.room = await joinRoom(url, { token, timeoutMs: 30000 });
    return performance.now() - t0;
  }, { url: `${API.replace(/^http/, 'ws')}/ws/room/${rid}`, token });
  return { page, ms };
}

// Received audio over every remote track of one bot.
const received = page => page.evaluate(async () => {
  const out = { received: 0, lost: 0, jitter: [] };
  (await window.room.sub?.getStats())?.forEach(s => {
    if (s.type !== 'inbound-rtp' || s.kind !== 'audio') return;
    out.received += s.packetsReceived || 0;
    out.lost += Math.max(0, s.packetsLost || 0);
    out.jitter.push(s.jitter || 0);
  });
  return out;
});

const rids = [];
let failed = 0;
try {
  for (let i = 0; i < ROOMS; i++) rids.push((await api('POST', '/api/room', { key: `bench-${Date.now()}-${i}` })).room_id);
  console.log(`${ROOMS} rooms x ${PEOPLE} people (${SPEAKERS} speaking), ${SECONDS}s`);
  const joins = await Promise.allSettled(rids.flatMap(rid =>
    Array.from({ length: PEOPLE }, (_, n) => bot(rid, `bot-${n}`, n < SPEAKERS))));
  const bots = joins.filter(j => j.status === 'fulfilled').map(j => j.value);
  failed = joins.length - bots.length;
  for (const j of joins.filter(j => j.status === 'rejected').slice(0, 5)) console.log('  join failed:', j.reason.message.split('\n')[0]);
  const ms = bots.map(b => b.ms);
  console.log(`joined ${bots.length}/${joins.length}  join time p50 ${pct(ms, 0.5).toFixed(0)} ms  p95 ${pct(ms, 0.95).toFixed(0)} ms`);

  await sleep(SECONDS * 1000);
  const stats = await Promise.all(bots.map(b => received(b.page).catch(() => null)));
  const ok = stats.filter(Boolean);
  const rx = ok.reduce((a, s) => a + s.received, 0), lost = ok.reduce((a, s) => a + s.lost, 0);
  const jitter = ok.flatMap(s => s.jitter).map(j => j * 1000);
  console.log(`received ${rx} audio packets  loss ${(100 * lost / Math.max(1, rx + lost)).toFixed(2)}%` +
    `  jitter p50 ${pct(jitter, 0.5).toFixed(1)} ms  p95 ${pct(jitter, 0.95).toFixed(1)} ms`);
  const sfu = (await api('GET', '/metrics')).split('\n').filter(l => /^voxwire_(sfu_(participants|packets_lost|jitter)|room_participants)/.test(l));
  console.log(sfu.map(l => `  ${l}`).join('\n'));
} catch (e) {
  console.error(e);
  failed++;
} finally {
  await Promise.all(rids.map(rid => api('DELETE', `/api/room/${rid}`).catch(() => {})));
  await browser.close();
  http.close();
}
process.exit(failed ? 1 : 0);
