import assert from 'node:assert/strict';
import { test } from 'vitest';
import { showsWorkspace } from './workspace-evidence.mjs';

const cwd = '/local/work';
const field = '<label for="path">工作目录</label><input id="path" type="text" value="/old">';
const entry = value => '<dl><div><dt>工作目录</dt><dd>' + value + '</dd></div></dl>';
const readout = entry(cwd);
const panel = entry('<span class="agent-panel__path"><span>/local</span><span>/work</span></span><button>复制</button>');

function shown(html, { value = cwd, expected = cwd, details = false } = {}) {
  const root = document.createElement('section');
  document.body.append(root);
  try {
    root.innerHTML = html;
    for (const node of root.querySelectorAll('*')) {
      node.checkVisibility = () => !node.closest('[hidden],.transparent');
      node.getBoundingClientRect = () => ({ width: node.matches('.zero') ? 0 : 120, height: 18 });
    }
    if (root.querySelector('input')) root.querySelector('input').value = value;
    return showsWorkspace(root, { cwd: expected, details });
  } finally {
    root.remove();
  }
}

test('the visible, labelled input holds the current directory without repeating it in prose', () => {
  assert.equal(shown(field), true);
  assert.equal(shown(field, { expected: '/old' }), false);
});

test('the earlier read-only row and a split path in the original panel retain their own evidence', () => {
  assert.equal(shown(readout), true);
  assert.equal(shown(panel, { details: true }), true);
  assert.equal(shown(field, { details: true }), false);
});

test.each([
  ['wrong value with the expected path elsewhere', field + '<p>' + cwd + '</p>', '/other'],
  ['prefix in another path', entry(cwd + 'space')],
  ['hidden row', '<div hidden>' + readout + '</div>'],
  ['transparent field with a stale hint', '<div class="transparent">' + field + '</div><p>' + cwd + '</p>'],
  ['zero-sized value', entry(cwd).replace('<dd>', '<dd class="zero">')],
  ['wrong label', readout.replace('工作目录', '模型')],
  ['missing label', '<div>' + cwd + '</div>'],
  ['duplicate directories', readout + readout],
  ['conflicting presentations', field + readout, '/other'],
  ['unrelated field', '<label for="missing">工作目录</label><input><p>' + cwd + '</p>'],
])('%s does not confirm the original working directory', (_, html, value) => {
  assert.equal(shown(html, { value }), false);
});

test('the panel cannot use a title, another row or a hidden path segment to mask a mismatch', () => {
  for (const html of [
    panel.replace('/work', '/other').replace('<button>', '<button title="' + cwd + '">'),
    panel.replace('/work', '/other') + '<p>' + cwd + '</p>',
    panel.replace('<span>/work', '<span hidden>/work'),
  ]) assert.equal(shown(html, { details: true }), false);
});

test('missing directory evidence cannot pass with an empty expected value', () => {
  assert.equal(shown(readout, { expected: '' }), false);
  assert.equal(shown(field, { expected: null }), false);
});
