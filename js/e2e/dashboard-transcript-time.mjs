// Run with node js/e2e/dashboard-transcript-time.mjs after installing Playwright and Chromium in js/.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { chromium } from 'playwright';

const dashboard = await readFile(new URL('../../web/dashboard.html', import.meta.url));
const browser = await chromium.launch();
try {
  const page = await browser.newPage();
  await page.route('http://localhost:8000/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/') return route.fulfill({ contentType: 'text/html', body: dashboard });
    if (path === '/api/health') return route.fulfill({ json: { version: 'test' } });
    if (path === '/api/usage') return route.fulfill({ json: { per_day: [] } });
    if (path === '/api/sessions') return route.fulfill({
      json: { active: [], recent: [{ session_id: 'one', status: 'ended' }] },
    });
    if (path === '/api/session/one/transcript') return route.fulfill({
      json: { transcript: [
        { role: 'user', text: 'Hello', t: 65.4 },
        { role: 'ai', text: 'Hi there', t: 3725.9 },
        { role: 'user', text: 'No time' },
      ] },
    });
    if (path === '/api/session/one') return route.fulfill({ json: { metadata: {} } });
    return route.fulfill({ status: 404, body: '' });
  });
  await page.goto('http://localhost:8000/');
  await page.locator('#refresh').click();
  await page.locator('#rows tr').click();
  await page.locator('#dTranscript .turn').first().waitFor();
  const lines = await page.locator('#dTranscript .turn').evaluateAll(nodes => nodes.map(n => ({
    time: n.querySelector('.time')?.textContent ?? null,
    muted: n.querySelector('.time')?.classList.contains('muted') ?? false,
    text: n.textContent,
  })));
  assert.equal(lines.length, 3);
  assert.equal(lines[0].time, '1:05');
  assert.equal(lines[0].muted, true);
  assert.match(lines[0].text, /^1:05 CallerHello/);
  assert.equal(lines[1].time, '62:05');
  assert.equal(lines[2].time, null);
  assert.match(lines[2].text, /CallerNo time/);
} finally {
  await browser.close();
}
