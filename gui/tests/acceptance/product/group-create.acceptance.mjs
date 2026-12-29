import assert from 'node:assert/strict';
import test from 'node:test';
import { verifyCreation } from './group-create-checks.mjs';

const expected = {
  group: 'g.prepared', opened: 'g.created', title: '新建协作群', org: '设计/甲', names: ['owner', 'member'],
};

function sequence() {
  const { title, opened: conversationId, org } = expected;
  const owner = { memberId: 'user:owner', manager: true };
  const member = { memberId: 'user:member', manager: false };
  const root = { ok: true, title, createdBy: owner.memberId, conversationId, groupId: conversationId };
  return [
    {
      method: 'create', start: 1, end: 2,
      params: { title, members: [], idempotencyKey: 'create' },
      result: { ...root, members: [owner] },
    },
    {
      method: 'members.add', start: 3, end: 4,
      params: { conversationId, member: 'org/' + encodeURIComponent(org) + '/' + member.memberId, idempotencyKey: 'add' },
      result: { ok: true, conversationId, members: [owner, member], entryId: 'entry' },
    },
    {
      method: 'get', start: 5, end: 6, params: { conversationId },
      result: { ...root, members: [member, owner], self: owner.memberId, canManageMembers: true },
    },
  ];
}

test('G01 accepts a single new root opened after adding the selected account and reading both members', () => {
  assert.equal(verifyCreation(sequence(), expected), expected.opened);
});

for (const [reason, corrupt] of [
  ['creation during cancellation', events => events.unshift({ ...events[0], start: -2, end: -1 })],
  ['two creations with only one addition', events => events.unshift(events[0])],
  ['creation before confirmation', ([create]) => { create.start = -1; }],
  ['a missing creation receipt', ([create]) => { create.result = null; }],
  ['a child conversation', ([create]) => { create.result.groupId = 'g.another'; }],
  ['addition before the creation receipt', ([create]) => { create.end = 4; }],
  ['the wrong creator', ([create]) => { create.result.createdBy = 'user:other'; }],
  ['a different root in the addition', ([, add]) => { add.params.conversationId = 'g.another'; }],
  ['a different organisation', ([, add]) => { add.params.member = 'org/other/user:member'; }],
  ['a failed addition', ([, add]) => { add.result.ok = false; }],
  ['a missing final read', events => events.pop()],
  ['a read before the addition finished', ([, , read]) => { read.start = 3; }],
  ['a different signed-in account', ([, , read]) => { read.result.self = 'user:other'; }],
  ['a namesake read back instead of the target', ([, , read]) => { read.result.members[0] = { memberId: 'user:other' }; }],
  ['a different group with the same title open', (_, view) => { view.opened = 'g.namesake'; }],
]) {
  test('G01 rejects ' + reason, () => {
    const events = sequence();
    const view = { ...expected };
    corrupt(events, view);
    assert.throws(() => verifyCreation(events, view), assert.AssertionError);
  });
}
