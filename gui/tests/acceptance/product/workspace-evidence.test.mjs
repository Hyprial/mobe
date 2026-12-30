import assert from 'node:assert/strict';
import { within } from '@testing-library/dom';
import { afterEach, test, vi } from 'vitest';
import { discardWorkspace, showsWorkspace } from './workspace-evidence.mjs';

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
    layout(root);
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

function layout(root) {
  const boxes = new Map();
  let next = 4;
  for (const node of root.querySelectorAll('*')) {
    node.checkVisibility = () => !node.closest('[hidden],.transparent');
    const part = node.parentElement.matches('.agent-panel__path,dd') && node.localName === 'span';
    const index = [...root.querySelectorAll('label,dt,input,dd')].indexOf(node);
    const left = part ? next : (index + 1) * 135;
    if (part) next += 42;
    const width = node.matches('.zero') ? 0 : part ? 40 : 120;
    node.getBoundingClientRect = () => ({
      width, height: 18, left, right: left + width, top: 0, bottom: 18,
    });
    if (part || index >= 0 && !node.querySelector('.agent-panel__path')) boxes.set(node, node.getBoundingClientRect());
  }
  const path = root.querySelector('.agent-panel__path,dd.reverse');
  if (path?.classList.contains('reverse')) {
    const [a, b] = path.children;
    const first = boxes.get(a);
    boxes.set(a, boxes.get(b));
    boxes.set(b, first);
    a.getBoundingClientRect = () => boxes.get(a);
    b.getBoundingClientRect = () => boxes.get(b);
  }
  vi.spyOn(document, 'createRange').mockImplementation(() => {
    let parent;
    return {
      selectNodeContents(node) { parent = node.parentElement; },
      getBoundingClientRect: () => parent.getBoundingClientRect(),
    };
  });
  Object.defineProperty(document, 'elementFromPoint', {
    configurable: true,
    value: x => [...boxes].find(([node, rect]) =>
      !node.matches('.clipped') && rect.left <= x && x < rect.right)?.[0] ?? root,
  });
}

afterEach(() => {
  vi.restoreAllMocks();
  delete document.elementFromPoint;
  document.body.replaceChildren();
});

test.each([
  ['wrong live input and a matching hint', entry('<input aria-label="工作目录"><span>' + cwd + '</span>')],
  ['a competing field alongside a readout', readout + '<input aria-label="工作目录">'],
  ['two accessible workspace fields', field + '<input aria-label="工作目录" value="/other">'],
  ['readout with an editable region', entry('<span contenteditable="true">' + cwd + '</span>')],
])('%s cannot use a hint for the working directory', (_, html) => {
  assert.equal(shown(html, { value: '/wrong' }), false);
});

test('a second same-name textbox cannot accompany the correctly labelled input', () => {
  assert.equal(shown(field + '<input aria-label="工作目录" value="/other">'), false);
});

test('a clipped end or visually reversed path cannot confirm the path in the panel', () => {
  assert.equal(shown(panel.replace('<span>/work', '<span class="clipped">/work'), { details: true }), false);
  assert.equal(shown(panel.replace('__path"', '__path reverse"'), { details: true }), false);
});

const split = entry('<span>/local</span><span>/work</span>');

test('the read-only working directory can use separate visible path fragments', () => {
  assert.equal(shown(split), true);
});

test.each([
  ['the entire row', readout.replace('<dd>', '<dd class="clipped">')],
  ['the first segment', split.replace('<span>/local', '<span class="clipped">/local')],
  ['the final segment', split.replace('<span>/work', '<span class="clipped">/work')],
  ['the visual order', split.replace('<dd>', '<dd class="reverse">')],
])('a broken read-only path cannot confirm a directory from text alone (%s)', (_, html) => {
  assert.equal(shown(html), false);
});

function editor({ local = field, outside = '', initial = cwd, result = 'restore', stage, change } = {}) {
  const form = document.createElement('div');
  form.innerHTML = '<section aria-label="本机运行">' + local + '</section>' + outside
    + '<button>放弃改动</button>';
  document.body.appendChild(form);
  const target = form.querySelector('input');
  target.value = initial;
  function apply(when) {
    if (stage !== when) return;
    if (change === 'label') form.querySelector('label').classList.add('clipped');
    if (change === 'input') target.classList.add('clipped');
    if (change === 'name') target.setAttribute('aria-label', '日志目录');
    if (change === 'reference') {
      const label = document.createElement('span');
      label.textContent = '日志目录';
      label.id = 'different-name';
      form.append(label);
      target.setAttribute('aria-labelledby', label.id);
    }
  }
  apply('initial');
  const writes = [];
  const locate = scope => ({
    getByRole(role, { name, exact }) {
      assert.equal(exact, true);
      const nodes = within(scope).queryAllByRole(role, { name });
      const node = nodes[0];
      const fieldHandle = {
        node,
        fill(value) { writes.push(node.id); node.value = value; apply('editing'); },
        inputValue: () => node.value,
        dispose() {},
      };
      return {
        ...fieldHandle,
        ...locate(node),
        count: () => nodes.length,
        isVisible: () => node && !node.hidden,
        isEditable: () => !node.readOnly && !node.disabled,
        elementHandle: () => fieldHandle,
        evaluate(fn, options) {
          return fn(node, { ...options, editor: options.editor?.node });
        },
        click() {
          target.value = result === 'wrong' ? '/wrong' : cwd;
          apply('restored');
          if (result === 'hidden') target.hidden = true;
          if (result === 'replace') {
            const copy = target.cloneNode();
            copy.checkVisibility = target.checkVisibility;
            copy.getBoundingClientRect = target.getBoundingClientRect;
            target.replaceWith(copy);
          }
          node.hidden = true;
        },
        waitFor: ({ state }) => assert.ok(node.hidden && state === 'hidden'),
      };
    },
  });
  layout(form);
  return { form: locate(form), writes };
}

test('a local read-only row cannot borrow a working-directory input from another area', async () => {
  const { form, writes } = editor({ local: readout, outside: field });
  assert.equal(await discardWorkspace(form, cwd, '/alternate'), false);
  assert.deepEqual(writes, []);
});

test('the original path must match before the first edit', async () => {
  const { form, writes } = editor({ initial: '/wrong' });
  assert.equal(await discardWorkspace(form, cwd, '/alternate'), false);
  assert.deepEqual(writes, []);
});

test('only the local input is changed when a second area uses the same label', async () => {
  const { form, writes } = editor({ outside: field.replaceAll('path', 'aux') });
  assert.equal(await discardWorkspace(form, cwd, '/alternate'), true);
  assert.deepEqual(writes, ['path']);
});

test.each(['restore', 'hidden', 'replace', 'wrong'])('the same visible control must show the original after discard (%s)', async result => {
  const { form, writes } = editor({ result });
  assert.equal(await discardWorkspace(form, cwd, '/alternate'), result === 'restore');
  assert.deepEqual(writes, ['path']);
});

for (const stage of ['initial', 'editing', 'restored']) {
  test.each(['input', 'label', 'name', 'reference'])('a visible and unambiguous control is required during ' + stage + ' (%s)', async change => {
    const { form, writes } = editor({ stage, change });
    assert.equal(await discardWorkspace(form, cwd, '/alternate'), false);
    assert.deepEqual(writes, stage === 'initial' ? [] : ['path']);
  });
}

test('a clipped label or input cannot stand in for the visible edit form', () => {
  assert.equal(shown(field.replace('<label', '<label class="clipped"')), false);
  assert.equal(shown(field.replace('<input', '<input class="clipped"')), false);
  assert.equal(shown(field.replace('<input', '<input aria-label="日志目录"')), false);
});
