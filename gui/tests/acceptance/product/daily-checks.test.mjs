import { expect, it } from 'vitest';
import { clearedConversation, matchesPublication, ownsOpenMenu, readOriginalPost, samePublisher, visibleText } from './daily-checks.mjs';

const author = '发布人　甲';
const scope = '可见范围　项目协作群 的群成员';
const correct = (by, audience) => matchesPublication(by, audience, '甲', '项目协作群');

it('recognizes the current member and only the source group', () => {
  expect(correct(author, scope)).toBe(true);
  expect(correct('发布人：甲', '可见范围：项目协作群的群成员')).toBe(true);
});

it.each(['发布人：', '发布人　乙', '发布人　甲乙'])('rejects an incorrect publisher field %s', by => {
  expect(correct(by, scope)).toBe(false);
});

it.each(['可见范围　其他测试群 的群成员', '可见范围　除项目协作群外所有人', '可见范围　项目协作群 的群成员及访客'])(
  'rejects an incorrect audience field %s', audience => expect(correct(author, audience)).toBe(false),
);

const user = 'user:a';
const party = { kind: 'user', id: user };
const row = { from: user, author: user, publishedBy: user };
const post = { author: party, publishedBy: party };

it('requires both persisted identities to match the sender', () => {
  expect(samePublisher(row, post, user)).toBe(true);
  for (const key of ['from', 'author', 'publishedBy']) {
    expect(samePublisher({ ...row, [key]: 'user:b' }, post, user)).toBe(false);
  }
  for (const key of ['author', 'publishedBy']) {
    expect(samePublisher(row, { ...post, [key]: { ...party, id: 'user:b' } }, user)).toBe(false);
    expect(samePublisher(row, { ...post, [key]: { ...party, kind: 'agent' } }, user)).toBe(false);
  }
});

it.each([
  [1, true, '1', '1'],
  [1, false, '1', null],
  [2, true, '1', null],
  [0, false, '', null],
  [1, true, '11', '11'],
])('checks badge count %i and visibility %s before using text %s', async (count, visible, text, expected) => {
  const locator = {
    count: async () => count,
    isVisible: async () => visible,
    innerText: async () => text,
  };
  expect(await visibleText(locator)).toBe(expected);
});

function rowState({ rows = 1, visible = true, id = 'chat', current = 'true', badges = 0 } = {}) {
  const item = document.createElement('li');
  item.dataset.conversationId = id;
  const row = document.createElement('button');
  if (current !== null) row.setAttribute('aria-current', current);
  item.append(row);
  if (badges) {
    const badge = document.createElement('span');
    badge.className = 'ui-list-row__badge';
    const text = document.createElement('span');
    text.setAttribute('aria-hidden', 'true');
    text.textContent = String(badges);
    badge.append(text);
    row.append(badge);
  }
  return {
    count: async () => rows,
    isVisible: async () => visible,
    evaluateAll: async (check, target) => check(Array(rows).fill(row), target),
  };
}

it.each([
  ['removed row', { rows: 0 }],
  ['duplicated row', { rows: 2 }],
  ['hidden row', { visible: false }],
  ['replacement row', { id: 'other' }],
  ['unselected row', { current: null }],
  ['remaining badge', { badges: 1 }],
])('rejects an unread reset on a redrawn list with a %s', async (_, state) => {
  expect(await clearedConversation(rowState(state), 'chat')).toBe(false);
});

it('observes a selected conversation after list redraw before accepting an absent badge', async () => {
  const states = [{ badges: 1 }, { rows: 0 }, { current: null }, {}];
  const seen = [];
  for (const state of states) seen.push(await clearedConversation(rowState(state), 'chat'));
  expect(seen).toEqual([false, false, false, true]);
});

const original = { conversationId: 'group', messageId: 'post', from: user };
const drop = {
  method: 'conversations.post',
  request: { params: { conversationId: 'group' } },
  response: { result: { messageId: 'post' } },
};

function read({ group = 'group', method = 'conversations.history', status = 200, ok = true, entries = [original] } = {}) {
  return {
    method: () => 'POST',
    url: () => 'http://localhost/daemon/' + method,
    postDataJSON: () => ({ conversationId: group }),
    response: async () => ({ status: () => status, json: async () => ({ ok, result: { entries } }) }),
  };
}

it('requires history requested after the original post receipt was dropped', async () => {
  const dropped = [];
  const pending = readOriginalPost(read(), dropped, 'group', user);
  dropped.push(drop);
  expect(await pending).toBe(false);
  expect(await readOriginalPost(read(), dropped, 'group', user)).toBe(true);
  expect(await readOriginalPost(read(), [{ ...drop, request: { params: { conversationId: 'other' } } }], 'group', user)).toBe(false);
});

it.each([
  ['another operation', { method: 'conversations.get' }],
  ['another group', { group: 'other' }],
  ['HTTP failure', { status: 500 }],
  ['request failure', { ok: false }],
  ['empty history', { entries: [] }],
  ['unrelated message', { entries: [{ ...original, messageId: 'other' }] }],
  ['wrong returned group', { entries: [{ ...original, conversationId: 'other' }] }],
  ['wrong author', { entries: [{ ...original, from: 'user:b' }] }],
  ['duplicate message', { entries: [original, original] }],
])('does not count a history response with %s', async (_, state) => {
  expect(await readOriginalPost(read(state), [drop], 'group', user)).toBe(false);
});

it('requires the menu controlled by the trigger on the same card', () => {
  const trigger = document.createElement('button');
  const card = document.createElement('article');
  card.dataset.blockKey = 'group/post';
  const popup = document.createElement('div');
  popup.id = 'options';
  const menu = document.createElement('div');
  menu.setAttribute('role', 'menu');
  popup.append(menu);
  card.append(trigger, popup);
  expect(ownsOpenMenu(trigger)).toBe(false);
  trigger.setAttribute('aria-expanded', 'true');
  trigger.setAttribute('aria-controls', 'other');
  expect(ownsOpenMenu(trigger)).toBe(false);
  trigger.setAttribute('aria-controls', 'options');
  expect(ownsOpenMenu(trigger)).toBe(true);
  popup.remove();
  expect(ownsOpenMenu(trigger)).toBe(false);
});
