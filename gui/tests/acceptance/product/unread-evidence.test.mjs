import assert from 'node:assert/strict';
import { afterEach, test, vi } from 'vitest';
import { chatTotals, pairedCounts, unreadChats } from './unread-state.mjs';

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
  const render = () => {
    for (const el of [root, ...root.querySelectorAll('*')]) {
      el.checkVisibility = () => !el.closest('[hidden]');
      Object.defineProperty(el, 'innerText', { configurable: true, get: () => el.textContent });
      el.getBoundingClientRect = () => ({ width: 100, height: 24 });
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
  const initial = { counts, total: 3, selected: [] };
  const synced = { counts: [1, 0], total: 2, selected: [] };
  const opened = { ...synced, selected: ['two'] };
  assert.equal(pairedCounts(initial, counts), true);
  assert.equal(pairedCounts(synced, [1, 0], 3), true);
  assert.equal(pairedCounts(opened, [1, 0], 3, 'two'), true);
  assert.equal(pairedCounts(synced, [1, 0], 3, 'two'), false);
  assert.equal(pairedCounts(opened, [1, 0], 3, 'one'), false);
  assert.equal(pairedCounts({ ...opened, selected: ids }, [1, 0], 3, 'two'), false);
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
    assert.equal(pairedCounts({ counts: [1, 0], total: 2, selected: [], ...delta }, [1, 0], 3), false);
  });
}

test('the changed pair needs a valid original total even when its two rows look correct', () => {
  assert.equal(pairedCounts({ counts, total: 1, selected: [] }, counts), false);
  const changed = { counts: [1, 0], total: 1, selected: [] };
  for (const missing of [null, undefined, 1, '2', NaN]) {
    assert.equal(pairedCounts(changed, [1, 0], missing), false);
  }
  assert.equal(pairedCounts(changed, [1, 0], 2), true);
  assert.equal(pairedCounts(null, counts), false);
});

test('an exit in progress cannot prove a cleared row', async () => {
  const sample = session([0, 1], 1, cleared);
  sample.root.querySelector('li').removeAttribute('data-object-id');
  assert.equal(await verify(sample, [0, 1]), false);
});
