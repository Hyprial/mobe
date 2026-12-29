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
    for (const kind of ['background', 'other', 'foreign', 'mutation', 'verify']) {
      await t.test(kind, async () => {
        await page.setContent('<section><button>核实结果</button></section>');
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
