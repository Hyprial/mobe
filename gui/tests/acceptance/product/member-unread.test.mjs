import assert from 'node:assert/strict';
import { test } from 'vitest';
import { beforeClick, controlMember, groupSnapshot, matchesWindow, received } from './member-unread.mjs';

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
    sidebar: { counts: [unread, 0, 1], selected: [current ? 'direct' : 'elsewhere'], others: [], main: 0, total: unread + 1 },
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
    for (const change of [{ counts: [unread, 0] }, { counts: [unread, 1, 0] }, { counts: [1 - unread, 0, 1] }, { total: unread },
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

test('private checks retain a nonempty unread group and its exact preview', async () => {
  const control = { conversationId: 'g.keep', messageId: 'keep-id', message: '对照群消息' };
  const group = { conversationId: control.conversationId, unreadCount: 1, lastReadMessageId: null,
    preview: { messageId: control.messageId, excerpt: control.message, bodyOmitted: false } };
  const read = items => groupSnapshot({ call: async () => ({ items }) }, control);
  for (const items of [[], [group, group], ...[{ unreadCount: 0 }, { conversationId: 'g.other' },
    { lastReadMessageId: undefined }, { preview: null }, { preview: { ...group.preview, messageId: 'other' } },
    { preview: { ...group.preview, excerpt: '别的消息' } }, { preview: { ...group.preview, bodyOmitted: true } }]
    .map(change => [{ ...group, ...change }])]) await assert.rejects(read(items), assert.AssertionError);
  const original = await read([group]);
  assert.notDeepEqual(await read([{ ...group, lastReadMessageId: 'moved' }]), original);
  assert.notDeepEqual(await read([{ ...group, preview: { ...group.preview, fromDisplayName: 'changed' } }]), original);
});

test('an incorrect sidebar total fails its phase without preventing later independent observations', async () => {
  const { initialDirect } = await import('./member-unread.mjs');
  const record = [];
  const check = async (name, inspect) => {
    try {
      await inspect();
      return true;
    } catch (error) {
      if (!(error instanceof assert.AssertionError)) throw error;
      record.push(name);
      return false;
    }
  };
  const view = { counts: [0, 0, 1], main: 0, others: [], selected: ['direct'], total: 1 };
  for (const phase of ['action', 'recovery']) {
    assert.equal(await initialDirect(check, phase, view, 'direct'), true);
    assert.deepEqual(record, []);
    assert.equal(await initialDirect(check, phase, { ...view, total: 0 }, 'direct'), true);
    assert.deepEqual(record.splice(0), [phase]);
    for (const patch of [{ selected: ['other'] }, { counts: [1, 0, 0] }, { counts: [0, 0] }, { counts: [0, 2, 1] }]) {
      assert.equal(await initialDirect(check, phase, { ...view, ...patch }, 'direct'), false);
      assert.deepEqual(record.splice(0), [phase]);
    }
  }
});

test('only wait for membership while the new control group propagates', async () => {
  const actor = { from: 'b', call: async () => {
    throw new Error(JSON.stringify({ code }));
  } };
  let code = 'CONVERSATION_NOT_FOUND';
  const probe = () => controlMember(actor, 'g.control', 'a');
  assert.equal(await probe(), false);
  code = 'CONVERSATION_NOT_MEMBER';
  assert.equal(await probe(), false);
  code = 'ORG_SPACE_NOT_JOINED';
  await assert.rejects(probe, /ORG_SPACE_NOT_JOINED/u);
  const group = { self: 'b', createdBy: 'a', conversationId: 'g.control' };
  actor.call = async () => group;
  assert.equal(await probe(), true);
  for (const key of Object.keys(group)) {
    actor.call = async () => ({ ...group, [key]: 'wrong' });
    await assert.rejects(probe, assert.AssertionError);
  }
});
