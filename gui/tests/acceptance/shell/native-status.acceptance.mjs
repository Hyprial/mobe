import assert from 'node:assert/strict';
import { once } from 'node:events';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { JSDOM } from 'jsdom';

test('the same native status document follows install, service failure and retry fragments', async t => {
  const file = new URL('../../../../clients/native/src-tauri/ui/index.html', import.meta.url);
  const html = await readFile(file, 'utf8');
  const dom = new JSDOM(html, { url: 'tauri://localhost/index.html#installing', runScripts: 'dangerously' });
  t.after(() => dom.window.close());
  const { document, location } = dom.window;
  const navigate = async fragment => {
    const changed = once(dom.window, 'hashchange');
    location.hash = fragment;
    await changed;
  };
  const label = id => document.getElementById(id).textContent;
  assert.equal(label('status'), 'Installing mobe…');
  await navigate('initializing');
  assert.equal(label('status'), 'Initializing the mobe service…');
  await navigate('error=RETRY_INIT');
  assert.match(label('error'), /^RETRY_INIT: .*service/);
  assert.equal(document.getElementById('guidance').hidden, false);
  await navigate('starting');
  assert.equal(label('status'), 'Starting GUI…');
  assert.equal(label('error'), '');
  assert.equal(document.getElementById('guidance').hidden, true);
  await navigate('error=RETRY_INSTALL');
  assert.match(label('error'), /^RETRY_INSTALL: .*offline/);
});
