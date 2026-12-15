import assert from 'node:assert/strict';
import test from 'node:test';
import { chromium } from 'playwright-core';
import { withOrgApp } from './acceptance/org/org-page.mjs';
import { browserExecutable } from './support/browser.mjs';
import { openParityPage, parityUrl, startParityServers } from './support/dev-parity-browser.mjs';
import { inspectPopover, inspectSidebar } from './support/popover-browser.mjs';

for (const mode of ['dev', 'normal']) {
  test('all sidebar popovers on the ' + mode + ' entry', { timeout: 240_000 }, async () => {
    await withOrgApp({ prefix: 'popover-', mode, scenario: 'success' }, async ({ app }) => {
      await inspectSidebar(app.page, mode);
      assert.deepEqual(app.errors, []);
    });
  });
}

test('short notification panel and account surface in preview and dist-parity', async t => {
  const servers = await startParityServers();
  t.after(() => servers.dev.close());
  t.after(() => servers.production.close());
  const browser = await chromium.launch({ executablePath: browserExecutable(), headless: true });
  t.after(() => browser.close());
  const problems = [];
  for (const entry of ['dev', 'production']) {
    for (const width of [1440, 390]) {
      const { page, context } = await openParityPage(browser, {
        url: parityUrl(servers[entry].url, { scenario: 'j2=m04' }),
        viewport: { width, height: width === 390 ? 844 : 900 },
      });
      try {
        for (const name of ['account', 'bell']) {
          const label = ['parity', entry, width, name].join('-');
          problems.push(...await inspectPopover(page, name, label, { unavailable: true }));
        }
      } finally {
        await context.close();
      }
    }
  }
  assert.deepEqual(problems, []);
});
