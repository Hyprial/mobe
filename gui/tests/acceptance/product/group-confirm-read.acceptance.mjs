import assert from 'node:assert/strict';
import { mkdtemp, rmdir, unlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { pathToFileURL } from 'node:url';
import { launchBrowser } from '../support/browser.mjs';
import { clickAndRead } from './group-confirm-read.mjs';

test('attribute member reads to a real click and reject writes', async t => {
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage({ serviceWorkers: 'block' });
    page.setDefaultTimeout(1500);
    const directory = await mkdtemp(join(tmpdir(), 'confirm-'));
    t.after(() => rmdir(directory));
    const fixture = join(directory, 'blank.html');
    await writeFile(fixture, '<!doctype html>');
    try {
      await page.goto(pathToFileURL(fixture).href);
    } finally {
      await unlink(fixture);
    }
    await page.route('**/*', route => route.abort());
    for (const kind of ['background', 'other', 'foreign', 'mutation', 'verify',
      'replace-read', 'replace-write', 'replace-background', 'replace-outside', 'replace-confirm', 'replace-other', 'replace-ambiguous']) {
      await t.test(kind, async () => {
        const label = kind === 'replace-confirm' ? '确认移除' : '核实结果';
        await page.setContent(`<aside class="ui-object-panel"><button>${label}</button></aside>`);
        await page.evaluate(mode => {
          window.fetch = async (_, init) => Response.json({ ok: true, result: JSON.parse(init.body) });
          const send = (conversationId, operation, origin = '') => fetch(origin + '/daemon/request/conversations.' + operation, {
            method: 'POST', body: JSON.stringify({ conversationId, operation }),
          });
          const button = document.querySelector('button');
          button.addEventListener('pointerdown', () => send('one', 'get'));
          button.addEventListener('click', () => {
            if (mode === 'verify') send('one', 'get');
            if (mode === 'foreign') send('one', 'get', 'https://fixture.invalid');
            if (mode === 'other') send('two', 'get');
            if (mode === 'mutation') send('one', 'members.remove');
          });
        }, kind);
        const target = page.getByRole('button');
        const control = kind.startsWith('replace-') ? {
          evaluate: (...args) => target.evaluate(...args),
          async click() {
            await target.evaluate((button, mode) => {
              const replacement = button.cloneNode(true);
              if (mode === 'replace-outside') document.body.append(replacement);
              else button.replaceWith(replacement);
              button.remove();
              if (mode === 'replace-ambiguous') replacement.after(replacement.cloneNode(true));
              const send = (conversationId, operation) => fetch('/daemon/request/conversations.' + operation, {
                method: 'POST', body: JSON.stringify({ conversationId, operation }),
              });
              replacement.addEventListener('pointerdown', () => send('one', 'get'));
              replacement.addEventListener('click', () => {
                document.body.dataset.clicks = String(1 + Number(document.body.dataset.clicks ?? 0));
                if (mode !== 'replace-background') {
                  send(mode === 'replace-other' ? 'two' : 'one', mode === 'replace-write' ? 'members.remove' : 'get');
                }
              });
            }, kind);
            await target.first().click();
          },
        } : target;
        const attempt = clickAndRead(page, control, 'one');
        if (kind === 'verify' || kind === 'replace-read') {
          const response = await attempt;
          assert.deepEqual(response.result, { conversationId: 'one', operation: 'get' });
        } else {
          await assert.rejects(attempt, kind === 'mutation' || kind === 'replace-write' ? { code: 'ERR_ASSERTION' } : { name: 'TimeoutError' });
        }
        if (kind.startsWith('replace-')) assert.equal(await page.locator('body').getAttribute('data-clicks'), '1');
      });
    }
  } finally {
    await browser.close();
  }
});
