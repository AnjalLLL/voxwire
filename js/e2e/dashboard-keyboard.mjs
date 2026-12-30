// Run with node js/e2e/dashboard-keyboard.mjs after installing Playwright and Chromium in js/.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { chromium } from 'playwright';

const dashboard = await readFile(new URL('../../web/dashboard.html', import.meta.url));
const browser = await chromium.launch();
try {
  const page = await browser.newPage();
  let opened = [];
  await page.route('http://localhost:8000/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/') return route.fulfill({ contentType: 'text/html', body: dashboard });
    if (path === '/api/health') return route.fulfill({ json: { version: 'test' } });
    if (path === '/api/usage') return route.fulfill({ json: { per_day: [] } });
    if (path === '/api/sessions') return route.fulfill({
      json: { active: [], recent: [{ session_id: 'one', status: 'ended' }, { session_id: 'two', status: 'ended' }] },
    });
    const m = path.match(/^\/api\/session\/([^/]+)$/);
    if (m) { opened.push(m[1]); return route.fulfill({ json: { metadata: {} } }); }
    if (path.endsWith('/transcript')) return route.fulfill({ json: { transcript: [] } });
    return route.fulfill({ status: 404, body: '' });
  });
  await page.goto('http://localhost:8000/');
  await page.locator('#refresh').click();
  await page.waitForSelector('#rows tr button.link');
  await page.evaluate(() => { document.body.style.height = '3000px'; });
  const row = page.locator('#rows tr').first();
  const button = row.locator('button.link');
  assert.equal(await button.textContent(), 'one');
  assert.equal(await button.getAttribute('aria-label'), 'Open call one');
  assert.equal(await row.locator('td').last().locator('button').count(), 1);

  const act = async fn => { opened = []; await fn(); await page.waitForTimeout(200); return [...opened]; };

  // Space on the focused row opens the call, once, and does not scroll the page.
  assert.deepEqual(await act(async () => { await row.focus(); await page.keyboard.press('Space'); }), ['one']);
  assert.equal(await page.evaluate(() => window.scrollY), 0);

  // Enter on the row still opens it.
  assert.deepEqual(await act(async () => { await row.focus(); await page.keyboard.press('Enter'); }), ['one']);

  // Clicking anywhere on the row opens it.
  assert.deepEqual(await act(async () => { await row.locator('td').first().click(); }), ['one']);

  // The session button opens the call once by click, Enter and Space.
  assert.deepEqual(await act(async () => { await button.click(); }), ['one']);
  assert.deepEqual(await act(async () => { await button.focus(); await page.keyboard.press('Enter'); }), ['one']);
  assert.deepEqual(await act(async () => { await button.focus(); await page.keyboard.press('Space'); }), ['one']);
} finally {
  await browser.close();
}
