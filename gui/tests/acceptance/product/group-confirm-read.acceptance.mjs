import assert from 'node:assert/strict';
import test from 'node:test';
import { launchBrowser } from '../support/browser.mjs';
import { clickAndRead } from './group-confirm-read.mjs';

test('attribute member reads to a real click and reject writes', async t => {
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage({ serviceWorkers: 'block' });
    page.setDefaultTimeout(1500);
    await page.route('**/*', route => {
      if (route.request().isNavigationRequest()) return route.fulfill({ contentType: 'text/html', body: '<section></section>' });
      return route.fulfill({ json: { ok: true, result: route.request().postDataJSON() } });
    });
    await page.goto('https://fixture.invalid/');
    for (const kind of ['background', 'other', 'mutation', 'verify']) {
      await t.test(kind, async () => {
        await page.setContent('<section><button>核实结果</button></section>');
        await page.evaluate(mode => {
          const send = (conversationId, operation) => fetch('/daemon/request/conversations.' + operation, {
            method: 'POST', body: JSON.stringify({ conversationId, operation }),
          });
          const button = document.querySelector('button');
          button.addEventListener('pointerdown', () => send('one', 'get'));
          button.addEventListener('click', () => {
            if (mode === 'verify') send('one', 'get');
            if (mode === 'other') send('two', 'get');
            if (mode === 'mutation') send('one', 'members.remove');
          });
        }, kind);
        const attempt = clickAndRead(page, page.getByRole('button'), 'one');
        if (kind === 'verify') {
          const response = await attempt;
          assert.deepEqual(response.result, { conversationId: 'one', operation: 'get' });
        } else {
          await assert.rejects(attempt, kind === 'mutation' ? { code: 'ERR_ASSERTION' } : { name: 'TimeoutError' });
        }
      });
    }
  } finally {
    await browser.close();
  }
});
