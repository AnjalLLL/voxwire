// Run with node js/e2e/dashboard-recordings.mjs after installing Playwright and Chromium in js/.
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
    if (path.includes('/recording/')) return route.fulfill({ contentType: 'audio/wav', body: 'sample' });
    if (path === '/api/usage') return route.fulfill({ json: { per_day: [] } });
    if (path === '/api/sessions') return route.fulfill({
      json: { active: [], recent: ['one', 'two'].map(session_id => ({ session_id, status: 'ended' })) },
    });
    return route.fulfill({ json: { transcript: [] } });
  });
  await page.goto('http://localhost:8000/');
  await page.locator('#refresh').click();
  const recordings = page.locator('#dRec audio');
  const open = async id => {
    await page.locator('#rows tr').filter({ hasText: id }).click();
    await recordings.nth(1).waitFor();
    return recordings.evaluateAll(nodes => nodes.map(node => node.src));
  };
  const readable = urls => page.evaluate(list => Promise.all(list.map(async url => {
    try { return (await fetch(url)).ok; } catch { return false; }
  })), urls);

  const first = await open('one');
  assert.deepEqual(await readable(first), [true, true]);
  const second = await open('two');
  assert.deepEqual(await readable(first), [false, false]);
  assert.deepEqual(await readable(second), [true, true]);
} finally {
  await browser.close();
}
