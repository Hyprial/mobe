import assert from 'node:assert/strict';
import { afterEach, test, vi } from 'vitest';
import { chatTotals, pairedCounts, sidebarCounts, unreadChats } from './unread-state.mjs';

const ids = ['one', 'two'];
const counts = [1, 1];
const items = counts.map((unreadCount, i) => ({ conversationId: ids[i], unreadCount }));

function session(badges, total, replies = items) {
  const root = document.createElement('nav');
  root.className = 'app-sidebar';
  const header = total === null ? '' : '<div>会话未读 · ' + total + '</div>';
  const rows = badges.map((count, index) => {
    const mark = count ? '<span class="ui-list-row__badge"><span aria-hidden="true">' + count + '</span></span>' : '';
    return '<li data-conversation-id="' + ids[index] + '" data-object-id="object-' + index + '"><button class="ui-list-row">' + mark + '</button></li>';
  });
  root.innerHTML = header + '<nav aria-label="最近对话" data-recents="ready"><ul>' + rows.join('') + '</ul></nav>';
  document.body.replaceChildren(root);
  let painted, center;
  Object.defineProperty(document, 'elementFromPoint', {
    configurable: true, value: x => painted?.closest('[data-clipped]') ||
      painted?.closest('[data-slit]') && Math.abs(x - center) > 0.5 ? null :
      painted?.dataset.adjacent && painted.nextElementSibling && x - center > 1.1 ? painted.nextElementSibling : painted,
  });
  vi.spyOn(document, 'createRange').mockImplementation(() => {
    let element, start;
    const rect = () => {
      const box = element.getBoundingClientRect();
      painted = element;
      while (painted && getComputedStyle(painted).pointerEvents === 'none') painted = painted.parentElement;
      if (start === undefined) return box;
      center = box.x + start * 5 + 2.5;
      return new DOMRect(box.x + start * 5, box.y, 5, box.height);
    };
    return {
      selectNodeContents(text) { element = text.parentElement; },
      setStart(text, offset) { element = text.parentElement; start = offset; },
      setEnd() {},
      getClientRects: () => [rect()],
      getBoundingClientRect: rect,
    };
  });
  const render = () => {
    for (const el of [root, ...root.querySelectorAll('*')]) {
      el.checkVisibility = () => !el.closest('[hidden], [style*="opacity:0"]');
      Object.defineProperty(el, 'innerText', { configurable: true, get: () => el.textContent });
      const x = Number(el.dataset.left ?? 8);
      const y = Number(el.dataset.top ?? (el.closest('[data-recents]') ? 60 : 4));
      const width = el.dataset.narrow ? 5 : el.matches('li, button') ? 200 : Math.max(14, el.textContent.length * 5);
      el.getBoundingClientRect = () => el === root ? new DOMRect(0, 0, 320, 230) : new DOMRect(x, y, width, 18);
      Object.defineProperty(el, 'clientWidth', { configurable: true, value: width });
      Object.defineProperty(el, 'clientHeight', { configurable: true, value: Number(el.dataset.height ?? 18) });
    }
  };
  const locate = nodes => ({
    count: async () => nodes.length,
    waitFor: async () => assert.equal(nodes.length, 1),
    allTextContents: async () => nodes.map(node => node.textContent),
    getByRole: role => locate(nodes.flatMap(node => [...node.querySelectorAll(role)])),
    locator: selector => locate(nodes.flatMap(node => [...node.querySelectorAll(selector)])),
    evaluate: (read, arg) => { render(); return read(nodes[0], arg); },
  });
  return {
    root,
    page: {
      locator: selector => locate([...document.querySelectorAll(selector)]),
      getByRole: () => locate([root.querySelector('nav')]),
    },
    fixture: { data: ids.map(conversationId => ({ conversationId })) },
    ipc: async (method, params) => {
      assert.equal(method, 'conversations.unread.list');
      assert.deepEqual(params.conversationIds, ids);
      return { items: replies };
    },
  };
}

async function verify(sample, expected = counts, active) {
  vi.useFakeTimers();
  const done = chatTotals(sample, expected, active).then(() => true, error => {
    if (!(error instanceof assert.AssertionError)) throw error;
    return false;
  });
  await vi.runAllTimersAsync();
  return done;
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  delete document.elementFromPoint;
  document.body.replaceChildren();
});

test('two independent group counts and the visible chat total agree, including reversed replies', async () => {
  assert.ok(await verify(session(counts, 2, [...items].reverse())));
});

for (const [label, change] of Object.entries({
  'missing total': root => root.firstChild.remove(),
  'hidden total': root => root.firstChild.hidden = true,
  'wrong total': root => root.firstChild.textContent = '会话未读 · 3',
  'approximate total': root => root.firstChild.textContent = '会话未读 · 2+',
  'duplicate total': root => root.prepend(root.firstChild.cloneNode(true)),
  'bell instead of total': root => root.firstChild.textContent = '通知，2 条未读',
  'preview instead of total': root => root.querySelector('button').append(root.firstChild),
  'hidden badge': root => root.querySelector('.ui-list-row__badge').hidden = true,
  'missing row': root => root.querySelector('li').remove(),
  'duplicate row': root => root.querySelector('ul').append(root.querySelector('li').cloneNode(true)),
  'hidden numeric span': root => root.querySelector('[aria-hidden]').hidden = true,
  'two badges': root => root.querySelector('button').append(root.querySelector('.ui-list-row__badge').cloneNode(true)),
  'padded digits': root => root.querySelector('[aria-hidden]').textContent = '01',
  'stale recents': root => root.querySelector('nav').dataset.recents = 'loading',
  'stale list error': root => root.querySelector('nav').insertAdjacentHTML('afterbegin', '<div class="recents__error">无法读取</div>'),
  'progress instead of a readable conversation': root => root.querySelector('li').removeAttribute('data-object-id'),
  'duplicate list': root => root.append(root.querySelector('nav').cloneNode(true)),
})) {
  test('rejects ' + label + ' even with correct group replies', async () => {
    const sample = session(counts, 2);
    change(sample.root);
    assert.equal(await verify(sample), false);
  });
}

const cleared = [{ ...items[0], unreadCount: 0 }, items[1]];
for (const [label, rows] of Object.entries({
  missing: [items[1]], duplicate: [...cleared, items[1]], foreign: [{ ...cleared[0], conversationId: 'wrong' }, items[1]],
  absent: [{ conversationId: 'one' }, items[1]], negative: [{ ...items[0], unreadCount: -1 }, items[1]],
  nonInteger: [{ ...items[0], unreadCount: 0.2 }, items[1]], text: [{ ...items[0], unreadCount: '0' }, items[1]],
})) {
  test('invalid group evidence never proves zero unread: ' + label, async () => {
    await assert.rejects(unreadChats(session([0, 1], 1, rows)), assert.AssertionError);
  });
}

test('requires the original row to be selected and the other unread to remain', async () => {
  const sample = session([0, 1], 1, cleared);
  assert.equal(await verify(sample, [0, 1], 'one'), false);
  sample.root.querySelector('button').setAttribute('aria-current', 'true');
  assert.equal(await verify(sample, [0, 1], 'one'), true);
  sample.root.querySelectorAll('button')[1].setAttribute('aria-current', 'true');
  assert.equal(await verify(sample, [0, 1], 'one'), false);
});

test('only a hidden or absent zero total is valid after both groups were read', async () => {
  const sample = session([0, 0], 0, items.map(row => ({ ...row, unreadCount: 0 })));
  assert.equal(await verify(sample, [0, 0]), false);
  sample.root.firstChild.hidden = true;
  assert.equal(await verify(sample, [0, 0]), true);
  sample.root.firstChild.remove();
  assert.equal(await verify(sample, [0, 0]), true);
});

test('paired windows preserve unrelated counts and only B selects the second conversation', () => {
  const initial = { counts, total: 3, selected: [], others: [['three', 1]] };
  const synced = { ...initial, counts: [1, 0], total: 2 };
  const opened = { ...synced, selected: ['two'] };
  assert.equal(pairedCounts(initial, counts), true);
  assert.equal(pairedCounts(synced, [1, 0], initial), true);
  assert.equal(pairedCounts(opened, [1, 0], initial, 'two'), true);
  assert.equal(pairedCounts(synced, [1, 0], initial, 'two'), false);
  assert.equal(pairedCounts(opened, [1, 0], initial, 'one'), false);
  assert.equal(pairedCounts({ ...opened, selected: ids }, [1, 0], initial, 'two'), false);
});

for (const [label, delta] of Object.entries({
  'unchanged total': { total: 3 },
  'unrelated message cleared': { total: 1 },
  'hidden positive total': { total: 0 },
  'unavailable total': { total: null },
  'wrong target read': { counts: [0, 1] },
  'missing target row': { counts: [1] },
  'extra target row': { counts: [1, 0, 0] },
  'unconfirmed read': { counts: [1, null] },
})) {
  test('paired windows reject ' + label, () => {
    const initial = { counts, total: 3, selected: [], others: [['third', 1]] };
    assert.equal(pairedCounts({ ...initial, counts: [1, 0], total: 2, ...delta }, [1, 0], initial), false);
  });
}

test('the changed pair needs a valid original total even when its two rows look correct', () => {
  assert.equal(pairedCounts({ counts, total: 1, selected: [], others: [] }, counts), false);
  const changed = { counts: [1, 0], total: 1, selected: [], others: [] };
  for (const missing of [null, undefined, 1, '2', NaN]) {
    assert.equal(pairedCounts(changed, [1, 0], missing), false);
  }
  assert.equal(pairedCounts(changed, [1, 0], { ...changed, total: 2, counts }), true);
  assert.equal(pairedCounts(null, counts), false);
});

test('an exit in progress cannot prove a cleared row', async () => {
  const sample = session([0, 1], 1, cleared);
  sample.root.querySelector('li').removeAttribute('data-object-id');
  assert.equal(await verify(sample, [0, 1]), false);
});
test('the entire count must be visible immediately before recent conversations', async () => {
  const sample = session(counts, 2);
  const label = sample.root.firstChild;
  label.innerHTML = '<span>会话未读</span> · <span>2</span>';
  assert.equal(await verify(sample), true);
  label.innerHTML = '会话未读 · <span style="opacity:0">2</span>';
  assert.equal(await verify(sample), false);
  label.innerHTML = '<span style="opacity:0">会话未读</span> · 2';
  assert.equal(await verify(sample), false);
  label.textContent = '会话未读 · 2';
  sample.root.append(label);
  assert.equal(await verify(sample), false);
});

test('a transparent digit in an otherwise visible badge cannot prove a row count', async () => {
  const sample = session(counts, 2);
  sample.root.querySelector('[aria-hidden]').innerHTML = '<span style="opacity:0">1</span>';
  assert.equal(await verify(sample), false);
});

test('selection belongs to the visible row button and cannot be supplied by a menu', async () => {
  const sample = session([0, 1], 1, cleared);
  const [first, second] = sample.root.querySelectorAll('li');
  first.insertAdjacentHTML('beforeend', '<button hidden aria-current="true">menu</button>');
  assert.equal(await verify(sample, [0, 1], 'one'), false);
  first.firstChild.setAttribute('aria-current', 'true');
  second.append(first.lastChild);
  assert.equal(await verify(sample, [0, 1], 'one'), true);
});

async function pairedView(extra, original, selected, total) {
  const sample = session(original ? counts : [1, 0], total);
  const list = sample.root.querySelector('ul');
  if (selected) list.lastChild.firstChild.setAttribute('aria-current', 'true');
  const template = list.firstChild;
  for (const [id, value] of extra) {
    const row = template.cloneNode(true);
    row.dataset.conversationId = id;
    row.dataset.objectId = 'obj-' + id;
    if (value) row.querySelector('[aria-hidden]').textContent = String(value);
    else row.querySelector('.ui-list-row__badge').remove();
    list.prepend(row);
  }
  return sidebarCounts(sample.page, ids);
}

for (const active of [undefined, 'two']) {
  test('preserve unrelated unread identities on ' + (active ? 'the opener' : 'the observing window'), async () => {
    const baseline = [['x', 1], ['y', 0]];
    const first = await pairedView(baseline, true, false, 3);
    assert.ok(pairedCounts(first, counts));
    const matches = async (rows, total = 2) => pairedCounts(
      await pairedView(rows, false, active, total), [1, 0], first, active,
    );
    assert.equal(await matches([...baseline].reverse()), true);
    assert.equal(await matches([['x', 0], ['y', 1]]), false);
    assert.equal(await matches([['x', 2], ['y', 0]]), false);
    assert.equal(await matches([['x', 1], ['x', 0]]), false);
    assert.equal(await matches([['y', 0]]), false);
    assert.equal(await matches(baseline, 1), false);
    assert.equal(pairedCounts(await pairedView(baseline, true, false, 2), counts), false);
  });
}

for (const [label, digit] of Object.entries({
  'off screen': '<span data-left="-3000">1</span>',
  'below the viewport': '<span data-top="9999">1</span>',
  'clipped horizontally': '<span style="overflow-x:hidden"><span data-left="32">1</span></span>',
  'clipped vertically': '<span style="overflow-y:clip"><span data-top="120">1</span></span>',
  'transparent ink': '<span style="color:transparent">1</span>',
})) {
  test('cannot read a count with its digit ' + label, async () => {
    const sample = session([0, 1], 1, cleared);
    const header = sample.root.firstChild;
    header.innerHTML = '会话未读 · ' + digit;
    assert.equal(await verify(sample, [0, 1]), false);
    header.textContent = '会话未读 · 1';
    sample.root.querySelector('[aria-hidden]').innerHTML = digit;
    assert.equal(await verify(sample, [0, 1]), false);
  });
}

test('a nested sidebar control cannot supply the total through a plain wrapper', async () => {
  const sample = session(counts, 2);
  for (const tag of ['button', 'span role="button"', 'div role="toolbar"', 'div class="app-sidebar__toolbar"',
    'span class="app-sidebar__identity"', 'div class="app-sidebar__footer"']) {
    const wrapped = '<' + tag + '>会话未读 · 2</' + tag.split(' ')[0] + '>';
    sample.root.firstChild.innerHTML = wrapped;
    assert.equal(await verify(sample), false, tag);
    sample.root.firstChild.innerHTML = '会话未读 · 2' + wrapped;
    assert.equal(await verify(sample), true, tag);
  }
});

test('the total and its digits are above recents on screen even with CSS reordering', async () => {
  const sample = session(counts, 2);
  sample.root.firstChild.dataset.top = '130';
  assert.equal(await verify(sample), false);
  sample.root.firstChild.innerHTML = '<span data-top="15">会话未读</span> · <span data-top="130">2</span>';
  delete sample.root.firstChild.dataset.top;
  assert.equal(await verify(sample), false);
  sample.root.firstChild.innerHTML = '<span style="overflow-x:hidden">会话未读</span> · <span>2</span>';
  assert.equal(await verify(sample), true);
});

test('an unrelated unread clipped on reconnect cannot prove the unchanged count', async () => {
  for (const active of [undefined, 'two']) {
    const initial = await pairedView([['three', 1]], true, false, 3);
    const sample = session([1, 0], 2);
    if (active) sample.root.querySelectorAll('button')[1].setAttribute('aria-current', 'true');
    const extra = sample.root.querySelector('li').cloneNode(true);
    extra.dataset.conversationId = 'three';
    extra.dataset.objectId = 'object-3';
    sample.root.querySelector('ul').append(extra);
    const matches = async () => pairedCounts(await sidebarCounts(sample.page, ids), [1, 0], initial, active);
    assert.ok(await matches());
    extra.querySelector('[aria-hidden]').innerHTML = '<span style="overflow-x:hidden"><span data-left="32">1</span></span>';
    assert.equal(await matches(), false);
  }
});

test('a visible number must belong to its actual row, not just its DOM subtree', async () => {
  const sample = session(counts, 2);
  const first = sample.root.querySelector('[aria-hidden]');
  first.dataset.top = '85';
  assert.equal(await verify(sample), false);
  first.dataset.top = '60';
  assert.equal(await verify(sample), true);
  first.dataset.left = '231';
  assert.equal(await verify(sample), false);
});

for (const [kind, attrs] of [
  ['not hit at its displayed position', 'data-clipped'],
  ['only a central hairline', 'style="overflow-y:hidden" data-height="1" data-top="13"'],
]) {
  test('reject the badge or total when the digit is ' + kind, async () => {
    const sample = session([0, 1], 1, cleared);
    const header = sample.root.firstChild;
    header.innerHTML = '会话未读 · <span ' + attrs + '><span data-top="4">1</span></span>';
    assert.equal(await verify(sample, [0, 1]), false);
    header.textContent = '会话未读 · 1';
    sample.root.querySelector('[aria-hidden]').innerHTML =
      '<span ' + attrs.replace('13', '69') + '><span data-top="60">1</span></span>';
    assert.equal(await verify(sample, [0, 1]), false);
  });
}

test('read all digits in the order displayed, including other conversations after reconnect', async () => {
  const digits = (a, b) => '<span data-left="' + a + '">1</span><span data-left="' + b + '">2</span>';
  const sample = session([1, 0], 13);
  const list = sample.root.querySelector('ul');
  const extra = list.firstChild.cloneNode(true);
  extra.dataset.conversationId = 'third';
  extra.dataset.objectId = 'object-3';
  list.append(extra);
  const number = extra.querySelector('[aria-hidden]');
  const initial = { counts, total: 14, others: [['third', 12]], selected: [] };
  const matches = async () => pairedCounts(await sidebarCounts(sample.page, ids), [1, 0], initial);
  for (const [left, right, valid] of [[8, 14, true], [14, 8, false], [8, 8, false]]) {
    number.innerHTML = digits(left, right);
    sample.root.firstChild.textContent = '会话未读 · 13';
    assert.equal(await matches(), valid);
    number.textContent = '12';
    sample.root.firstChild.innerHTML = '会话未读 · ' + digits(left, right).replace('>2<', '>3<');
    assert.equal(await matches(), valid);
  }
});

function intersections() {
  const active = new Set();
  vi.stubGlobal('IntersectionObserver', class {
    constructor(callback) {
      this.callback = callback;
      active.add(this);
    }
    observe(target) {
      const { left, top, width, height } = target.getBoundingClientRect();
      const h = Number(target.closest('[data-intersection]')?.dataset.intersection ?? height);
      const w = Number(target.closest('[data-width]')?.dataset.width ?? width);
      const intersectionRect = new DOMRect(left + (width - w) / 2, top + (height - h) / 2, w, h);
      queueMicrotask(() => {
        if (active.has(this)) this.callback([{ target, isIntersecting: true, intersectionRect }]);
      });
    }
    disconnect() { active.delete(this); }
  });
  return active;
}

for (const where of ['badge', 'total', 'reconnected row']) {
  test('a pointer-transparent ' + where + ' still requires a visible digit', async () => {
    const active = intersections();
    const sample = session([1, 0], 1);
    const label = sample.root.firstChild;
    label.innerHTML = '会话未读 · <span>1</span>';
    let target = where === 'total' ? label.lastChild : sample.root.querySelector('.ui-list-row__badge');
    const before = { counts, total: 3, others: [['third', 1]], selected: [] };
    if (where === 'reconnected row') {
      const extra = sample.root.querySelector('li').cloneNode(true);
      extra.dataset.conversationId = 'third';
      extra.dataset.objectId = 'object-3';
      sample.root.querySelector('ul').append(extra);
      target = extra.querySelector('.ui-list-row__badge');
      label.lastChild.textContent = '2';
    }
    target.style.pointerEvents = 'none';
    for (const height of [18, 0, 1, 18]) {
      target.dataset.intersection = String(height);
      const view = await sidebarCounts(sample.page, ids);
      const good = where === 'reconnected row' ? pairedCounts(view, [1, 0], before) :
        view?.total === 1 && view.counts[0] === 1;
      assert.equal(good, height === 18);
      assert.equal(active.size, 0);
    }
  });
}

test('missing or unfinished intersection evidence cannot confirm a pointer-transparent count', async () => {
  const sample = session(counts, 2);
  sample.root.querySelector('[aria-hidden]').style.pointerEvents = 'none';
  vi.stubGlobal('IntersectionObserver', undefined);
  assert.equal(await verify(sample), false);
  const disconnect = vi.fn();
  vi.stubGlobal('IntersectionObserver', class {
    observe() {}
    disconnect = disconnect;
  });
  assert.equal(await verify(sample), false);
  assert.equal(disconnect.mock.calls.length, 1);
});

function addAssistant(sample, unread) {
  const card = document.createElement('button');
  card.dataset.mobeCard = 'true';
  card.className = 'mobe-card';
  card.setAttribute('aria-label', '和 mobe 对话，' + unread + ' 条未读');
  card.innerHTML = '<span class="ui-list-row__badge" aria-hidden="true">' + (unread > 99 ? '99+' : unread) + '</span>';
  sample.root.prepend(card);
  return card;
}

test('a constant surplus cannot stand for another conversation before or after synchronizing', async () => {
  const initial = await sidebarCounts(session(counts, 4).page, ids);
  const after = await sidebarCounts(session([1, 0], 3).page, ids);
  assert.equal(pairedCounts(initial, counts), false);
  assert.equal(pairedCounts(after, [1, 0], initial), false);
});

test('an isolated run must have no unplanned unread rows or assistant badge', async () => {
  const sample = session(counts, 2);
  const third = sample.root.querySelector('li').cloneNode(true);
  third.dataset.conversationId = 'third';
  third.dataset.objectId = 'three';
  sample.root.querySelector('ul').append(third);
  assert.equal(await verify(sample), false);
  third.remove();
  const card = addAssistant(sample, 1);
  assert.equal(await verify(sample), false);
  card.remove();
  assert.equal(await verify(sample), true);
});

test('the paired baseline includes the separate main assistant, even above the displayed cap', async () => {
  for (const value of [2, 102]) {
    const a = session(counts, value + 2);
    addAssistant(a, value);
    const first = await sidebarCounts(a.page, ids);
    assert.ok(pairedCounts(first, counts));
    const b = session([1, 0], value + 1);
    const card = addAssistant(b, value);
    const matches = async () => pairedCounts(await sidebarCounts(b.page, ids), [1, 0], first);
    assert.ok(await matches());
    card.setAttribute('aria-label', '和 mobe 对话，3 条未读');
    assert.equal(await matches(), false);
    card.remove();
    assert.equal(await matches(), false);
    const other = b.root.querySelector('li').cloneNode(true);
    other.dataset.conversationId = 'other';
    other.dataset.objectId = 'o';
    other.querySelector('[aria-hidden]').textContent = String(value);
    b.root.querySelector('ul').append(other);
    assert.equal(await matches(), false);
  }
});

for (const target of ['total', 'row', 'other row']) {
  for (const clipped of ['first', 'last']) {
    test('never shorten a split ' + target + ' with a partially clipped ' + clipped + ' digit', async () => {
      const extra = target === 'other row';
      const sample = session(counts, extra ? 3 : 2);
      const head = sample.root.firstChild;
      if (extra) {
        const third = sample.root.querySelector('li').cloneNode(true);
        third.dataset.conversationId = 'third';
        third.dataset.objectId = 'other';
        sample.root.querySelector('ul').append(third);
      }
      const node = target === 'total' ? head : sample.root.querySelectorAll('[aria-hidden]')[extra ? 2 : 0];
      const text = target === 'total' ? '2' : '1';
      const prefix = target === 'total' ? '会话未读 · ' : '';
      const digits = clipped === 'first' ? ['3', text] : [text, '3'];
      node.innerHTML = prefix + digits.map((digit, i) =>
        '<span data-left="' + (10 + i * 7) + '">' + digit + '</span>').join('');
      const affected = node.children[clipped === 'first' ? 0 : 1];
      const accepted = async () => pairedCounts(await sidebarCounts(sample.page, ids), counts);
      assert.equal(await accepted(), false);
      affected.dataset.slit = 'true';
      assert.equal(await accepted(), false);
      delete affected.dataset.slit;
      affected.style.color = 'transparent';
      assert.equal(await accepted(), false);
      affected.remove();
      assert.equal(await accepted(), true);
    });
  }
}

function withOtherCount(second, count) {
  const sample = session([1, second], 1 + second + count);
  const extra = sample.root.querySelector('li').cloneNode(true);
  extra.dataset.conversationId = 'extra';
  extra.dataset.objectId = 'other';
  const mark = extra.querySelector('.ui-list-row__badge');
  const visual = mark.querySelector('[aria-hidden]');
  visual.textContent = count > 99 ? '99+' : String(count);
  const full = document.createElement('span');
  full.className = 'ui-visually-hidden';
  full.textContent = '，' + count + ' 条未读';
  mark.append(full);
  sample.root.querySelector('ul').append(extra);
  return { ...sample, mark, visual, full };
}

for (const target of ['total', 'badge']) {
  test('adjoining spans keep the full ' + target + ' across a rounded pixel boundary', async () => {
    const sample = second => {
      const { page, root, visual } = withOtherCount(second, 102);
      const host = target === 'total' ? root.firstElementChild : visual;
      const digits = target === 'total' ? String(103 + second) : '99+';
      host.replaceChildren(target === 'total' ? '会话未读 · ' : '');
      const parts = Array.from(digits, (char, i) => {
        const span = document.createElement('span');
        span.dataset.left = String(48.25 + 5 * i);
        span.dataset.adjacent = 'true';
        span.textContent = char;
        host.append(span);
        return span;
      });
      return { read: () => sidebarCounts(page, ids), parts };
    };
    const before = await sample(1).read();
    assert.ok(pairedCounts(before, counts));
    const { read, parts } = sample(0);
    const matches = async () => pairedCounts(await read(), [1, 0], before);
    assert.ok(await matches());
    parts[1].dataset.left = '60';
    assert.equal(await matches(), false);
    parts[1].dataset.left = '53.25';
    assert.ok(await matches());
    parts[1].dataset.clipped = 'true';
    assert.equal(await matches(), false);
    delete parts[1].dataset.clipped;
    parts[1].dataset.left = '42';
    assert.equal(await matches(), false);
    parts[1].remove();
    assert.equal(await matches(), false);
  });
}

for (const count of [99, 100, 102]) {
  test('pairing keeps an unchanged conversation with ' + count + ' unread across the display cap', async () => {
    const before = await sidebarCounts(withOtherCount(1, count).page, ids);
    assert.ok(pairedCounts(before, counts));
    assert.deepEqual(before.others, [['extra', count]]);
    const sample = withOtherCount(0, count);
    const matches = async () => pairedCounts(await sidebarCounts(sample.page, ids), [1, 0], before);
    assert.ok(await matches());
    sample.full.textContent = '，' + (count + 1) + ' 条未读';
    assert.equal(await matches(), false);
    sample.full.textContent = '，' + count + ' 条未读';
    sample.visual.textContent = count > 99 ? String(count) : '99+';
    assert.equal(await matches(), false);
    sample.visual.textContent = count > 99 ? '99+' : '99';
    assert.ok(await matches());
  });
}

for (const [name, change] of Object.entries({
  missing: ({ full }) => full.remove(),
  outside: ({ full, mark }) => mark.after(full),
  conflicting: ({ visual }) => visual.after('3'),
  duplicate: ({ full, mark }) => mark.append(full.cloneNode(true)),
  nested: ({ full, mark }) => mark.appendChild(document.createElement('span')).append(full),
  padded: ({ full }) => full.textContent = '，0102 条未读',
  low: ({ full }) => full.textContent = '，99 条未读',
  unsafe: ({ full }) => full.textContent = '，9007199254740993 条未读',
  clipped: ({ visual }) => visual.dataset.slit = 'true',
})) test('a capped ordinary row requires its own full count, rejecting ' + name, async () => {
  const sample = withOtherCount(1, 102);
  change(sample);
  assert.equal(await sidebarCounts(sample.page, ids), null);
});

for (const target of ['total', 'row', 'other after reconnect', 'assistant']) {
  for (const through of [false, true]) {
    test('a central vertical sliver cannot prove the ' + target + ' count, pointer-transparent=' + through, async () => {
      const active = intersections();
      const extra = target === 'other after reconnect';
      const main = target === 'assistant';
      const row = session([1, 0], extra || main ? 2 : 1);
      const label = row.root.firstChild;
      label.innerHTML = '会话未读 · <span>' + (extra || main ? '2' : '1') + '</span>';
      let digit = target === 'total' ? label.lastChild : row.root.querySelector('[aria-hidden]');
      if (extra) {
        const third = row.root.querySelector('li').cloneNode(true);
        third.dataset.conversationId = 'third';
        third.dataset.objectId = 'three';
        row.root.querySelector('ul').append(third);
        digit = third.querySelector('[aria-hidden]');
      }
      if (main) digit = addAssistant(row, 1).querySelector('[aria-hidden]');
      const before = { counts, total: extra || main ? 3 : 2, selected: [], main: main ? 1 : 0, others: extra ? [['third', 1]] : [] };
      if (through) digit.style.pointerEvents = 'none';
      const matches = async () => pairedCounts(await sidebarCounts(row.page, ids), [1, 0], before);
      assert.ok(await matches());
      if (through) {
        digit.dataset.narrow = 'true';
        digit.dataset.width = '1';
      } else {
        digit.dataset.slit = 'true';
      }
      assert.equal(await matches(), false);
      delete digit.dataset.slit;
      delete digit.dataset.width;
      assert.ok(await matches());
      assert.equal(active.size, 0);
    });
  }
}
