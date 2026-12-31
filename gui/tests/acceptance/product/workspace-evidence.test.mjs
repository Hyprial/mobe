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

const computed = globalThis.getComputedStyle;

function layout(root) {
  vi.spyOn(globalThis, 'getComputedStyle').mockImplementation((node, pseudo) => {
    if (!pseudo) return computed(node);
    if (pseudo !== node.dataset.mask) return { content: 'none' };
    return {
      content: '""', position: 'absolute', pointerEvents: node.dataset.hit ? 'auto' : 'none', zIndex: '5',
      left: (node.dataset.left ?? '14') + 'px', top: (node.dataset.top ?? '0') + 'px', width: '12px', height: '18px',
      marginTop: (node.dataset.margin ?? '0') + 'px',
      translate: node.dataset.move ? '0px ' + (Number(node.dataset.move) / 18 * 100) + '%' : 'none',
      transform: node.dataset.shift ? 'matrix(1, 0, 0, 1, 0, ' + node.dataset.shift + ')' : 'none',
      backgroundColor: computed(node).backgroundColor, backgroundImage: 'none',
      ...JSON.parse(node.dataset.paint ?? '{}'),
    };
  });
  const boxes = new Map();
  let next = 4;
  for (const node of root.querySelectorAll('*')) {
    node.checkVisibility = () => node.style.opacity !== '0' && !node.closest('[hidden],.transparent');
    if (node.localName === 'i') {
      const left = node.parentElement.getBoundingClientRect().left + parseFloat(node.style.left);
      const width = parseFloat(node.style.width);
      node.getBoundingClientRect = () => ({ left, width, right: left + width, top: 0, bottom: 18, height: 18 });
      if (node.style.pointerEvents !== 'none') boxes.set(node, node.getBoundingClientRect());
      continue;
    }
    const outer = node.matches('.agent-panel__path-row');
    const part = !outer && node.parentElement.matches('.agent-panel__path,dd') && node.localName === 'span';
    const index = [...root.querySelectorAll('label:not([data-overlay]),dt,input,dd')].indexOf(node);
    const left = part || outer ? next : (index + 1) * 135;
    if (part) next += 42;
    const width = node.matches('.zero') ? 0 : part ? 40 : 120;
    node.getBoundingClientRect = () => ({
      width, height: 18, left, right: left + width, top: 0, bottom: 18,
    });
    if (part || index >= 0 && !node.querySelector('.agent-panel__path')) boxes.set(node, node.getBoundingClientRect());
  }
  const masks = [...root.querySelectorAll('[data-hit]')].map(node => {
    const left = node.getBoundingClientRect().left + Number(node.dataset.left);
    return [node, { left: Math.floor(left), right: left + 12 }];
  });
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
    let parent, size, from, to;
    return {
      selectNodeContents(node) {
        parent = node.parentElement;
        size = node.length;
        from = 0;
        to = size;
      },
      setStart(node, offset) {
        this.selectNodeContents(node);
        from = offset;
      },
      setEnd(node, offset) {
        assert.equal(node.parentElement, parent);
        to = offset;
      },
      getBoundingClientRect() {
        const rect = parent.getBoundingClientRect();
        const unit = (rect.width + (parent.matches('.cropped') ? 12 : 0)) / size;
        return { ...rect, left: rect.left + unit * from, right: rect.left + unit * to, width: (to - from) * unit };
      },
    };
  });
  Object.defineProperty(document, 'elementsFromPoint', {
    configurable: true,
    value: x => [...boxes, ...masks].reverse().filter(([node, rect]) =>
      !(node.matches('.gap') && x >= rect.left + rect.width / 4 && x < rect.left + rect.width / 3) &&
      !node.matches('.clipped') && rect.left <= x && x < rect.right - (node.matches('.edge') ? 6 : node.matches('.rounded') ? 0.9 : 0)).map(([node]) => node),
  });
  Object.defineProperty(document, 'elementFromPoint', {
    configurable: true,
    value: x => document.elementsFromPoint(x, 0)[0] ?? root,
  });
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  delete document.elementsFromPoint;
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
  if (target) target.value = initial;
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
          if (nodes.length !== 1) throw new Error('strict locator mismatch');
          return fn(node, { ...options, editor: options.editor?.node });
        },
        click() {
          target.value = result === 'wrong' ? '/wrong' : initial;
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

test.each([
  [readout.replace('<dd>', '<dd class="cropped">'), false],
  [split.replace('<span>/work', '<span class="edge">/work'), false],
  [panel.replace('<span>/work', '<span class="cropped">/work'), true],
  [panel.replace('<span>/work', '<span class="edge">/work'), true],
  [panel.replace('<span>/local', '<span class="cropped">/local'), true],
])('partial clipping cannot prove a complete path (%s)', (html, details) => {
  assert.equal(shown(html, { details }), false);
});

test('a partial glyph on the ellipsis boundary can round into the next span', () => {
  const html = panel.replace('/local', '/local/extralong').replace('<span>/local',
    '<span class="agent-panel__path-head cropped rounded" style="overflow-x:hidden;text-overflow:ellipsis;white-space:nowrap">/local')
    .replace('<span>/work', '<span class="agent-panel__path-tail">/tmp/work');
  assert.equal(shown(html, { details: true, expected: '/local/extralong/tmp/work' }), true);
  assert.equal(shown(html.replace('path-tail', 'path-tail clipped'), { details: true, expected: '/local/extralong/tmp/work' }), false);
});

test('only the designated panel head can be ellipsized', () => {
  const shortened = panel.replace('<span>/local', '<span class="agent-panel__path-head cropped" style="overflow-x:hidden;text-overflow:ellipsis;white-space:nowrap">/local')
    .replace('<span>/work', '<span class="agent-panel__path-tail">/tmp/work');
  const expected = '/local/tmp/work';
  assert.equal(shown(shortened, { details: true, expected }), true);
  assert.equal(shown(shortened.replace('path-tail', 'path-tail cropped'), { details: true, expected }), false);
});

function detailLine(extra = '', row = '') {
  return '<dl><div><dt>工作目录</dt><dd class="agent-panel__path-cell">' +
    '<span class="agent-panel__path-row" ' + row + '><span class="agent-panel__path">' +
    '<span class="agent-panel__path-head">/local</span><span class="agent-panel__path-tail">/work</span>' +
    '</span><button aria-label="复制工作目录"></button>' + extra + '</span></dd></div></dl>';
}

test.each(['::before', '::after'])('a static translated host positions and clips its own %s', pseudo => {
  const options = { details: true };
  for (const effect of ['transform:translate(0)', 'translate:0px 0px']) {
    const mask = ' data-mask="' + pseudo + '" style="position:static;background:white;' + effect + '"';
    const sibling = detailLine('<i data-left="-70" ' + mask.replace('static;', 'static;display:block;left:116px;width:40px;pointer-events:none;') + '></i>');
    assert.equal(shown(sibling, options), false, effect);
    assert.equal(shown(sibling.replace('data-mask', 'data-move="18" data-mask'), options), true, effect);
    const head = detailLine().replace('path-head"', 'path-head" data-left="43"' +
      mask.replace('static;', 'static;display:block;overflow-x:hidden;'));
    assert.equal(shown(head, options), true, effect);
    assert.equal(shown(head.replace('43', '10'), options), false, effect);
  }
});

test.each(['::before', '::after'])('a hit on a fully transparent decoration with %s still needs the text beneath it', pseudo => {
  const options = { details: true };
  const outer = 'position:absolute;left:42px;width:40px;pointer-events:none;';
  const overlay = (ancestor, host) => detailLine('<i style="' + outer + ancestor + '"><i data-left="0" data-hit="yes" ' +
    'data-mask="' + pseudo + '" style="position:relative;left:0;width:40px;pointer-events:none;background:white;' +
    host + '"></i></i>');
  assert.equal(shown(overlay('', 'opacity:0'), options), true);
  assert.equal(shown(overlay('opacity:0', ''), options), true);
  assert.equal(shown(overlay('', ''), options), false);
  assert.equal(shown(overlay('', 'opacity:0').replace('path-tail', 'path-tail clipped'), options), false);
  assert.equal(shown(overlay('', 'opacity:0').replace('data-hit', 'role="button" data-hit'), options), false);
});

test.each(['::before', '::after'])('a %s hit outside a narrow icon cannot hide a control', pseudo => {
  const options = { details: true };
  const overlay = (tag, attributes, width, hit = true) => detailLine(
    '<' + tag + ' ' + attributes + ' data-overlay style="opacity:0;pointer-events:none"><i data-mask="' + pseudo +
    '" data-left="0" ' + (hit ? 'data-hit="yes"' : '') + ' style="position:relative;left:49px;width:' +
    width + 'px;pointer-events:none;background:white"></i></' + tag + '>');
  for (const width of [0, 1, 40]) {
    for (const [tag, attrs] of [['button', 'type="submit"'], ['a', 'href="#copy"'], ['span', 'role="button"'],
      ['span', 'tabindex="0"'], ['label', 'for="copy"']]) {
      assert.equal(shown(overlay(tag, attrs, width), options), false, tag + ' ' + attrs);
      assert.equal(shown(overlay(tag, attrs, width, false), options), true);
    }
    assert.equal(shown(overlay('span', '', width), options), true);
  }
});

test.each(['::before', '::after'])('a clear %s on a passive icon still requires the original text', pseudo => {
  const icon = '<i data-mask="' + pseudo + '" data-hit="yes" data-left="0" ' +
    'style="position:relative;left:45px;width:40px;background:transparent;pointer-events:none"></i>';
  const html = detailLine(icon);
  const options = { details: true };
  assert.equal(shown(html, options), true);
  assert.equal(shown(html.replace('path-tail', 'path-tail clipped'), options), false);
  assert.equal(shown(html.replace('transparent', 'white'), options), false);
  assert.equal(shown(html.replace('<i ', '<i role="button" '), options), false);
});

test.each(['::before', '::after'])('%s padding covers the tail and contributes to percentage translation', pseudo => {
  const options = { details: true };
  const mask = props => detailLine('', 'data-mask="' + pseudo + '" data-left="42" style="position:relative" ' +
    "data-paint='" + JSON.stringify({ backgroundColor: 'white', boxSizing: 'content-box', ...props }) + "'");
  const padding = { width: '0px', height: '0px', paddingLeft: '18px', paddingRight: '22px',
    paddingTop: '10px', paddingBottom: '8px' };
  assert.equal(shown(mask(padding), options), false);
  for (const translate of ['100% 0px', '0px 100%']) {
    assert.equal(shown(mask({ ...padding, translate }), options), true);
  }
  const sized = { ...padding, width: '10px', height: '9px' };
  assert.equal(shown(mask({ ...sized, translate: '0px 100%' }), options), true);
  assert.equal(shown(mask({ ...sized, translate: '100% 0px' }), options), true);
  assert.equal(shown(mask({ ...sized, translate: '0px -100%', top: '27px' }), options), false);
  assert.equal(shown(mask({ ...sized, translate: '-100% 0px', left: '92px' }), options), false);
  assert.equal(shown(mask({ boxSizing: 'border-box', width: '40px', paddingLeft: '15px', left: '128px',
    translate: '-100% 0px' }), options), true);
});

test.each(['::before', '::after'])('the %s host and its ancestors limit the visible paint', pseudo => {
  const cover = (parent, host) => {
    const frame = 'position:absolute;width:40px;pointer-events:none;';
    const mask = '<i data-mask="' + pseudo + '" data-left="0" data-paint=\'{"backgroundColor":"white"}\' ' +
      'style="' + frame + 'left:0;' + host + '"></i>';
    return shown(detailLine('<i style="' + frame + 'left:42px;' + parent + '">' + mask + '</i>'), { details: true });
  };
  for (const effect of ['opacity:0', 'clip-path:inset(100%)']) {
    assert.equal(cover('', effect), true);
    assert.equal(cover(effect, ''), true);
  }
  assert.equal(cover('opacity:1', 'clip-path:inset(0)'), false);
});

function paintedPrefix(style, surface, left = 43, layer = 'auto') {
  const attribute = surface === 'host' ? '' :
    `data-mask="${surface}" data-left="0" data-paint='{"backgroundColor":"white","zIndex":"${layer}"}'`;
  const color = surface === 'host' ? 'white' : 'transparent';
  const z = surface === 'host' ? layer : 'auto';
  const mask = `<i ${attribute} style="position:absolute;pointer-events:none;left:${left}px;width:12px;` +
    `background:${color};z-index:${z}"></i>`;
  return detailLine('', 'style="position:relative"').replace('path-head">/local',
    `path-head" style="${style}">/local${mask}`);
}

test.each(['host', '::before', '::after'])('a %s follows the containing block past a static prefix', surface => {
  for (const overflow of ['hidden', 'clip']) {
    const prefix = 'overflow-x:' + overflow + ';position:';
    assert.equal(shown(paintedPrefix(prefix + 'relative', surface), { details: true }), true);
    assert.equal(shown(paintedPrefix(prefix + 'static', surface), { details: true }), false);
    assert.equal(shown(paintedPrefix(prefix + 'relative', surface, 12), { details: true }), false);
  }
});

test.each(['host', '::before', '::after'])('paint containment clips the %s but layout alone does not', surface => {
  for (const contain of ['paint', 'content', 'strict', 'layout paint', 'layout']) {
    const css = 'position:static;overflow:visible;contain:' + contain;
    assert.equal(shown(paintedPrefix(css, surface), { details: true }), contain !== 'layout', contain);
    assert.equal(shown(paintedPrefix(css, surface, 12), { details: true }), false, contain);
  }
});

function stackedPrefix(surface, head, tail, position, layer = 5) {
  return paintedPrefix('contain:layout;z-index:' + head, surface, 43, layer)
    .replace('class="agent-panel__path"', 'class="agent-panel__path" style="display:flex"')
    .replace('path-tail"', `path-tail" style="position:${position};z-index:${tail}"`);
}

test.each(['host', '::before', '::after'])('the %s stays within the prefix stacking context', surface => {
  const visible = (head, tail) => shown(stackedPrefix(surface, head, tail, 'relative'), { details: true });
  assert.equal(visible('auto', 'auto'), true);
  assert.equal(visible(2, 1), false);
  assert.equal(visible(1, 2), true);
});

test.each(['host', '::before', '::after'])('a negative %s stays in its prefix stacking context', surface => {
  const visible = (head, tail) => shown(stackedPrefix(surface, head, tail, 'relative', -1), { details: true });
  assert.equal(visible(2, 1), false);
  assert.equal(visible(1, 2), true);
  assert.equal(visible(2, 2), true);
});

test.each(['host', '::before', '::after'])('a static flex tail can paint over the %s', surface => {
  const visible = (head, tail) => shown(stackedPrefix(surface, head, tail, 'static'), { details: true });
  assert.equal(visible(1, 2), true);
  assert.equal(visible(2, 1), false);
  assert.equal(visible(0, 0), true);
  assert.equal(visible(0, 'auto'), false);
  assert.equal(visible(-1, 'auto'), true);
});

test.each(['::before', '::after'])('the %s from an ellipsized prefix is clipped at its padding edge', pseudo => {
  const options = { details: true, expected: '/storage/original/abc/work' };
  const html = detailLine().replace('path-head">/local', 'path-head cropped" data-mask="' + pseudo +
    '" data-left="43" style="position:relative;background:white;overflow-x:hidden;text-overflow:ellipsis;' +
    'white-space:nowrap">/storage/original').replace('path-tail">/work', 'path-tail">/abc/work');
  assert.equal(shown(html, options), true);
  assert.equal(shown(html.replace('43', '10'), options), false);
  const clipped = html.replace('overflow-x:hidden', 'overflow-x:clip');
  assert.equal(shown(clipped, options), true);
  assert.equal(shown(clipped.replace('43', '10'), options), false);
  assert.equal(shown(clipped.replace('text-overflow:ellipsis', 'text-overflow:clip'), options), false);
  const plain = html.replace('head cropped', 'head');
  assert.equal(shown(plain, options), true);
  assert.equal(shown(plain.replace('overflow-x:hidden', 'overflow-x:visible'), options), false);
});

test.each(['::before', '::after'])('the outer path row can paint over the tail with %s', pseudo => {
  const row = 'data-mask="' + pseudo + '" data-left="48" style="position:relative;background:white"';
  assert.equal(shown(detailLine('', row), { details: true }), false);
  assert.equal(shown(detailLine('', row + ' data-move="18"'), { details: true }), true);
});

test.each(['::before', '::after'])('a transparent %s on the path row may receive a pointer over the text', pseudo => {
  const row = 'data-mask="' + pseudo + '" data-hit="yes" data-left="48" style="position:relative;background:transparent"';
  assert.equal(shown(detailLine('', row), { details: true }), true);
  assert.equal(shown(detailLine('', row.replace('transparent', 'white')), { details: true }), false);
  const clipped = detailLine('', row).replace('path-tail"', 'path-tail clipped"');
  assert.equal(shown(clipped, { details: true }), false);
});

test.each(['::before', '::after'])('a clear row %s over the shortened prefix still requires the original text', pseudo => {
  const row = 'data-mask="' + pseudo + '" data-hit="prefix" data-left="14" style="position:relative;background:transparent"';
  const html = detailLine('', row).replace('path-head">/local', 'path-head cropped" ' +
    'style="overflow-x:hidden;text-overflow:ellipsis;white-space:nowrap">/storage/original')
    .replace('path-tail">/work', 'path-tail">/abc/work');
  const options = { details: true, expected: '/storage/original/abc/work' };
  assert.equal(shown(html, options), true);
  assert.equal(shown(html.replace('transparent', 'white'), options), false);
  assert.equal(shown(html.replace('head cropped', 'head cropped clipped'), options), false);
});

test.each(['::before', '::after'])('the tail %s can cross onto an adjacent glyph without painting it', pseudo => {
  const html = detailLine().replace('path-tail"', 'path-tail" data-mask="' + pseudo + '" data-hit="edge" ' +
    'data-left="-9" style="position:relative;background:transparent"');
  assert.equal(shown(html, { details: true }), true);
  assert.equal(shown(html.replace('transparent', 'white'), { details: true }), false);
  assert.equal(shown(html.replace('path-head"', 'path-head edge"'), { details: true }), false);
});

test.each(['::before', '::after'])('a clear %s may hit the last pixel at a fractional boundary', pseudo => {
  const html = detailLine().replace('path-tail"', 'path-tail" data-mask="' + pseudo + '" data-hit="edge" ' +
    'data-left="-3.1" style="position:relative;background:transparent"');
  assert.equal(shown(html, { details: true }), true);
  assert.equal(shown(html.replace('path-head"', 'path-head edge"'), { details: true }), false);
});

test.each(['none', 'auto'])('sibling decoration on the original path row with pointer events %s', events => {
  const mask = '<i style="position:absolute;left:42px;width:40px;background:white;pointer-events:' + events + '"></i>';
  assert.equal(shown(detailLine(mask), { details: true }), false);
  assert.equal(shown(detailLine(mask.replace('42px', '420px')), { details: true }), true);
  assert.equal(shown(detailLine(mask.replace('white', 'transparent')), { details: true }), true);
});

test.each(['none', 'auto'])('paint on a transparent layer still hides text with pointer events %s', events => {
  for (const details of [false, true]) {
    const decorate = paint => (details ? panel : readout).replace('/work', '/work' +
      '<i style="position:absolute;left:14px;width:12px;background:transparent;pointer-events:' + events + ';' + paint + '"></i>');
    for (const paint of ['border-left:8px solid white', 'box-shadow:inset 0 0 0 9px white']) {
      assert.equal(shown(decorate(paint), { details }), false, paint);
      assert.equal(shown(decorate(paint.replace('white', 'transparent')), { details }), true);
      assert.equal(shown(decorate(paint).replace('14px', '420px'), { details }), true);
    }
  }
});

test.each(['none', 'auto'])('inset shadows cannot borrow a clear background with pointer events %s', events => {
  const overlay = '<i style="position:absolute;left:14px;width:12px;background:transparent;pointer-events:' + events +
    ';box-shadow:0px 0px 0px 1px transparent, inset 12px 0 white"></i>';
  assert.equal(shown(readout.replace('/work', '/work' + overlay)), false);
});

test.each(['/work', 'cal/work', 'l/work'])('the ellipsis must leave both final segments intact (%s)', tail => {
  const expected = '/storage/long/local/work';
  const head = expected.slice(0, -tail.length);
  const html = panel.replace('<span>/local</span>', '<span class="agent-panel__path-head cropped" ' +
    'style="overflow-x:hidden;text-overflow:ellipsis;white-space:nowrap">' + head + '</span>')
    .replace('<span>/work', '<span class="agent-panel__path-tail">' + tail);
  assert.equal(shown(html, { expected, details: true }), false);
  assert.equal(shown(html.replace(' cropped', ''), { expected, details: true }), true);
});

test.each(['', 'e', 'space', 'rivate-workspace'])('a shortened directory name cannot be hidden in an ellipsized head (%s)', tail => {
  const expected = '/local/projects/private-workspace';
  const prefix = expected.slice(0, expected.length - tail.length);
  const html = entry('<span class="agent-panel__path"><span class="agent-panel__path-head cropped" ' +
    'style="overflow-x:hidden;text-overflow:ellipsis;white-space:nowrap">' + prefix + '</span>' +
    '<span class="agent-panel__path-tail">' + tail + '</span></span>');
  assert.equal(shown(html, { details: true, expected }), false);
});

test.each([false, true])('an interior gap concealing letters invalidates the directory (details %s)', details => {
  const expected = '/tmp/private-workspace';
  const html = details
    ? entry('<span class="agent-panel__path"><span>/tmp</span><span class="gap">/private-workspace</span></span>')
    : entry(expected).replace('<dd>', '<dd class="gap">');
  assert.equal(shown(html, { details, expected }), false);
  assert.equal(shown(html.replace('class="gap"', ''), { details, expected }), true);
});

test.each([false, true])('paint over the path cannot pass by ignoring pointer events (details %s)', details => {
  const row = details ? panel : readout;
  const overlay = '<i style="position:absolute;left:14px;width:12px;background:white;pointer-events:none"></i>';
  const html = row.replace('/work', '/work' + overlay);
  assert.equal(shown(html, { details }), false);
  assert.equal(shown(html.replace('white', 'transparent'), { details }), true);
  assert.equal(shown(html.replace('white', 'rgba(255, 255, 255, 0)'), { details }), true);
  assert.equal(shown(html.replace('14px', '122px'), { details }), true);
  assert.equal(shown(html.replace('absolute', 'absolute;z-index:-1'), { details }), true);
});

test.each(['::before', '::after'])('%s cannot cover the name in a read-only row or the panel', pseudo => {
  for (const details of [false, true]) {
    const row = details ? panel : readout;
    const tag = details ? '<span>/work' : '<dd>';
    const html = row.replace(tag, tag.replace('>', ' data-mask="' + pseudo + '" style="position:relative;background:white">'));
    assert.equal(shown(html, { details }), false);
    assert.equal(shown(html.replace('white', 'transparent'), { details }), true);
  }
});

test.each(['::before', '::after'])('%s uses its painted position after margins and translation', pseudo => {
  vi.stubGlobal('DOMMatrixReadOnly', class {
    constructor(value) {
      this.m41 = 0;
      this.m42 = value === 'matrix(1, 0, 0, 1, 0, 18)' ? 18 : -18;
    }
  });
  for (const details of [false, true]) {
    const row = details ? panel : readout;
    const tag = details ? '<span>/work' : '<dd>';
    for (const offset of ['margin', 'shift', 'move']) {
      for (const [top, dy, expected] of [[0, 18, true], [18, -18, false]]) {
        const attrs = `data-mask="${pseudo}" data-top="${top}" data-${offset}="${dy}" style="position:relative;background:white"`;
        assert.equal(shown(row.replace(tag, tag.replace('>', ' ' + attrs + '>')), { details }), expected);
      }
    }
  }
});

test.each([false, true])('empty decorations cannot prove or obscure the text below them (details %s)', details => {
  const row = details ? panel : readout;
  for (const style of ['background:transparent', 'background:rgba(255,255,255,0)', 'opacity:0;pointer-events:none']) {
    const overlay = '<i style="position:absolute;left:14px;width:12px;' + style + '"></i>';
    const html = row.replace('/work', '/work' + overlay);
    assert.equal(shown(html, { details }), true);
    assert.equal(shown(html.replace('/work', '/bad'), { details }), false);
    assert.equal(shown(html.replace('/work', '<span hidden>/work</span>'), { details }), false);
  }
});

const journey = vi.hoisted(() => ({}));
vi.mock('./workspace-start.mjs', () => ({
  startInWorkspace: record => { journey.start = record; },
}));
vi.mock('./journey.mjs', () => ({
  product: (_, exercise) => { journey.exercise = exercise; },
  desktop: (_, visit) => journey.session && visit(journey.session),
  button: () => ({ click: async () => {} }),
}));
vi.mock('./agent-setup.mjs', () => ({
  name: 'local', duty: 'private duty', writeMethods: ['agent.start'],
  editor: async () => journey.form,
  tab: () => ({ click: async () => {} }),
  agents: visit => visit({ fixture: { agent: { cwd: '/local/work' } }, ipc: async () => ({ cell: {} }) }),
}));
vi.mock('../support/browser.mjs', () => ({ openContacts: async () => {}, openFromPlus: async () => {} }));
vi.mock('../support/home.mjs', () => ({ CONNECTED_READY: '.connected' }));
vi.mock('node:fs/promises', () => ({ mkdir: async () => {} }));

function steps(only) {
  const results = {};
  return {
    results, block: key => { results[key] = 'BLOCKED'; },
    check: async (key, exercise) => {
      if (only && key !== only) return false;
      try {
        await exercise();
        results[key] = 'PASS';
        return true;
      } catch (error) {
        if (!only && key !== 'recovery') throw error;
        results[key] = error instanceof assert.AssertionError ? 'FAIL' : 'BLOCKED';
        return false;
      }
    },
  };
}

test('duplicate local regions are a confirmed action failure before editing the duty', async () => {
  await import('./agent-duty.mjs');
  journey.session = null;
  const { form, writes } = editor({ outside: '<section aria-label="本机运行"></section>' });
  journey.form = { getByRole: (role, options) => role === 'region' ? form.getByRole(role, options) : {} };
  const record = steps('action');
  await journey.exercise(record);
  assert.equal(journey.start?.check, record.check);
  assert.equal(journey.start?.block, record.block);
  assert.equal(record.results.action, 'FAIL');
  assert.deepEqual(writes, []);
});

const titled = '<input title="工作目录">';
const excluded = field.replace('<input', '<input aria-hidden="true"');
test.each([
  ['editable', field, 'PASS'],
  ['read-only', readout, 'PASS'],
  ['title duplicate', field + titled, 'FAIL'],
  ['removed from accessibility tree', excluded, 'FAIL'],
  ['borrowed textbox', excluded + titled, 'FAIL'],
  ['read-only with title', readout + titled, 'FAIL'],
])('the final reopen verifies the role and original label (%s)', async (_, last, expected) => {
  const { chooseWorkspace } = await import('./workspace-choice.mjs');
  const agent = { actor: 'workspace-helper', agentId: 'original', cwd: '/isolated/private-workspace' };
  const duty = 'private duty';
  let opens = 0;
  const scope = current => {
    document.body.replaceChildren();
    const { form } = editor({ initial: agent.cwd, local: current.replace(cwd, agent.cwd) });
    return { getByRole: (role, options) => role === 'region' || role === 'button'
      ? form.getByRole(role, options) : { inputValue: () => duty, fill: async () => {} } };
  };
  let active = scope(field);
  const proxy = { getByRole: (...args) => active.getByRole(...args) };
  const link = { waitFor() {}, click() {} };
  const contacts = { ...link, getByText: () => link };
  journey.session = {
    root: '/isolated',
    page: {
      locator: () => contacts,
      getByRole: role => role === 'complementary' ? contacts : proxy,
      reload: () => { active = scope(++opens === 2 ? last : field); },
      waitForResponse: () => ({ status: () => 200, json: () => ({ ok: true, result: { created: true, agent } }) }),
    },
    ipc: method => method === 'agent.list' ? { agents: [agent] } : { cell: { params: { responsibility: duty } } },
    count: method => Number(['agent.create', 'agent.cell.update'].includes(method)),
  };
  const record = steps();
  await chooseWorkspace(record);
  assert.equal(opens, 2);
  assert.deepEqual(record.results, { action: 'PASS', outcome: 'PASS', recovery: expected });
});
