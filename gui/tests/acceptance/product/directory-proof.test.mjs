import assert from 'node:assert/strict';
import { test } from 'vitest';
import { createdLocally, listedExactly, onlyNewAgent, sameOtherListings } from './directory-proof.mjs';

const local = { agentId: 'a', uri: 'agent:a', actor: 'helper', owner: 'user:owner' };
const other = { ...local, agentId: 'b', uri: 'agent:b', actor: 'other' };
const target = { org: 'team', spaceId: 'space-a', listed: true };
const second = { org: 'team', spaceId: 'space-b', listed: false };
const before = { agentId: 'a', orgs: [{ ...target, listed: false }, second] };
const final = { agentId: 'a', orgs: [second, target] };

const owner = 'operator';
const inbox = 'user:u.ou_assigned';
const self = { owner, deviceId: 'here' };
const created = { owner, machine: 'here', agentId: 'a', uri: 'agent:operator:here:a' };
const targetUser = { status: 'local-inbox', actor: inbox, targetKind: 'user', targetUri: inbox, deliverable: true };

test('checks the account, local device and the paired user inbox as distinct identities', () => {
  assert.ok(createdLocally(created, self, [{ status: 'remote' }, targetUser], owner, inbox));
});

for (const [description, [agent, device, targets]] of Object.entries({
  'other owner': [{ ...created, owner: 'other', uri: 'agent:other:here:a' }, { ...self, owner: 'other' }],
  'another network owner': [created, { ...self, owner: 'other' }],
  'no network identity': [created, null],
  'another device': [{ ...created, machine: 'away', uri: 'agent:operator:away:a' }],
  'missing device': [{ ...created, machine: '', uri: 'agent:operator::a' }, { owner, deviceId: '' }],
  'wrong Agent number': [{ ...created, agentId: 'b' }],
  'missing Agent number': [{ ...created, agentId: '', uri: 'agent:operator:here:' }],
  'an unqualified URI': [{ ...created, uri: 'agent:a' }],
  'missing inbox': [created, self, []],
  'duplicate inbox': [created, self, [targetUser, targetUser]],
  'account name instead of inbox': [created, self, [{ ...targetUser, targetUri: owner, actor: owner }]],
  'another paired user': [created, self, [{ ...targetUser, targetUri: 'user:u.ou_other', actor: 'user:u.ou_other' }]],
  'incorrect actor': [created, self, [{ ...targetUser, actor: owner }]],
  'incorrect kind': [created, self, [{ ...targetUser, targetKind: 'agent' }]],
  'disabled delivery': [created, self, [{ ...targetUser, deliverable: false }]],
})) {
  test('rejects local creation evidence with ' + description, () => {
    assert.equal(createdLocally(agent, device === undefined ? self : device, targets ?? [targetUser], owner, inbox), false);
  });
}

test('the expected Agent joins the selected space only, independent of order and shared names', () => {
  assert.ok(listedExactly(final, local.agentId, target.spaceId, true));
  assert.ok(listedExactly(before, local.agentId, target.spaceId, false));
  assert.ok(sameOtherListings(before, final, target.spaceId));
  assert.ok(onlyNewAgent([other], [local, other], local));
});

for (const [description, result] of Object.entries({
  'another agent': { ...final, agentId: 'b' },
  'a different space': { ...final, orgs: [{ ...target, spaceId: 'space-b' }] },
  'no space': { ...final, orgs: [] },
  'duplicate space': { ...final, orgs: [target, target] },
  'not listed': before,
  'string flag': { ...final, orgs: [{ ...target, listed: 'true' }] },
})) {
  test('rejects listing evidence with ' + description, () => {
    assert.equal(listedExactly(result, local.agentId, target.spaceId, true), false);
  });
}

for (const [description, result] of Object.entries({
  'missing second entry': { ...final, orgs: [target] },
  'another Agent': { ...final, agentId: 'c' },
  'changed preference': { ...final, orgs: [target, { ...second, listed: true }] },
  'substituted space': { ...final, orgs: [target, { ...second, spaceId: 'space-c' }] },
  'duplicated entry': { ...final, orgs: [target, second, second] },
})) {
  test('detects unexpected changes to other listings: ' + description, () => {
    assert.equal(sameOtherListings(before, result, target.spaceId), false);
  });
}

for (const [description, after] of Object.entries({
  missing: [other],
  replacement: [local],
  duplicate: [other, local, local],
  'changed owner': [other, { ...local, owner: 'user:other' }],
  'changed identity': [other, { ...local, agentId: 'c' }],
  'changed existing agent': [local, { ...other, uri: 'agent:c' }],
})) {
  test('does not certify a creation with ' + description, () => {
    assert.equal(onlyNewAgent([other], after, local), false);
  });
}
