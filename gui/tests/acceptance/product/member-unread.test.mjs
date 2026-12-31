import assert from 'node:assert/strict';
import { test } from 'vitest';
import { beforeClick, matchesWindow, received } from './member-unread.mjs';

const a = { address: 'user:u.a' }, b = { address: 'user:u.b' };
const ref = { conversationId: 'direct', legacyConversationId: 'thread', peer: b.address };
const sent = { conversationId: 'thread', messageId: 'incoming', message: '新消息' };
const row = { ...sent, from: b.address, to: a.address, kind: 'message' };
const page = { ...ref, entries: [row], ok: true };

test('same conversation, direction, body and exact receipt are required on the receiving daemon', () => {
  assert.equal(received(a, b, ref, sent, page), true);
  for (const change of [{ from: a.address }, { to: b.address }, { messageId: 'copy' }, { conversationId: 'other' },
    { message: '同名' }, { kind: 'recap' }, { messageClass: 'system' }, { bodyOmitted: true }]) {
    assert.equal(received(a, b, ref, sent, { ...page, entries: [{ ...row, ...change }] }), false);
  }
  for (const change of [{ ok: false }, { entries: [row, row] }, { entries: [] }, { conversationId: 'other' },
    { legacyConversationId: 'other' }]) assert.equal(received(a, b, ref, sent, { ...page, ...change }), false);
  assert.equal(received(a, b, { ...ref, peer: a.address }, sent, page), false);
  assert.equal(received(a, b, ref, { ...sent, conversationId: 'other' }, page), false);
});

for (const mode of ['current', 'other', 'background']) {
  const current = mode === 'current';
  const unread = Number(!current);
  const expected = { mode, direct: 'direct', other: 'elsewhere', message: '新消息', id: 'incoming' };
  const correct = {
    sidebar: { counts: [unread, 0], selected: [current ? 'direct' : 'elsewhere'], others: [], main: 0, total: unread },
    preview: '新消息', body: current ? '新消息' : null, anchor: true, unchanged: true,
    marks: [],
  };
  test(mode + ' must bind preview, visible content, badge, total, read cursor and the bell', () => {
    assert.equal(matchesWindow(expected, correct), true);
    assert.equal(matchesWindow(expected, { ...correct, preview: null }), current);
    assert.equal(matchesWindow(expected, { ...correct, preview: '原消息' }), current);
    assert.equal(matchesWindow(expected, { ...correct, popup: true }), false);
    for (const change of [{ body: current ? null : '新消息' },
      { anchor: false }, { unchanged: false },
      { marks: ['incoming'] }, { marks: [null] }, { marks: ['other-id'] }, { marks: ['incoming', 'incoming'] }]) {
      assert.equal(matchesWindow(expected, { ...correct, ...change }), false);
    }
    for (const change of [{ counts: [0, 1] }, { counts: [1 - unread, 0] }, { total: 1 - unread },
      { selected: [] }, { selected: ['wrong'] }, { others: [['wrong', 1]] }, { main: 1 }]) {
      assert.equal(matchesWindow(expected, { ...correct, sidebar: { ...correct.sidebar, ...change } }), false);
    }
  });
}

for (const [name, before, after, focus, verdict] of [
  ['stable', true, true, true, 'PASS'],
  ['appears only after click', false, true, true, 'FAIL'],
  ['click hides it', true, false, true, 'FAIL'],
  ['absent', false, false, true, 'FAIL'],
  ['focus interrupted', false, false, false, 'BLOCKED'],
]) test(name, async () => {
  const calls = [];
  const result = await beforeClick({
    sample: async () => { calls.push('snapshot'); return calls.includes('click') ? after : before; },
    click: async () => { calls.push('click'); return true; },
    active: async () => focus,
    wait: async check => { await check(); },
  });
  assert.equal(result, verdict);
  if (focus) {
    assert.equal(calls.indexOf('snapshot'), 0);
    assert.equal(calls.filter(item => item === 'click').length, 1);
    assert.equal(calls.at(-1), 'snapshot');
  } else assert.ok(!calls.includes('click'));
});
for (const point of ['click', 'sample']) test('a confirmed missing receipt stays failed if the later ' + point + ' is interrupted', async () => {
  let clicked = false;
  const verdict = await beforeClick({
    wait: async () => {},
    active: async () => true,
    sample: async () => {
      if (clicked) throw new Error('page closed');
      return false;
    },
    click: async () => {
      clicked = true;
      if (point === 'click') throw new Error('no control');
      return true;
    },
  });
  assert.equal(verdict, 'FAIL');
  assert.ok(clicked);
});

test('when the receipt was visible a missing control cannot silently pass', async () => {
  const controls = { sample: async () => true, active: async () => true, wait: async () => {} };
  assert.equal(await beforeClick({ ...controls, click: async () => false }), 'BLOCKED');
  await assert.rejects(beforeClick({ ...controls, click: async () => { throw new Error('closed'); } }), /closed/);
});
