import assert from 'node:assert/strict';
import test from 'node:test';
import { assertRoster, assertSafe, assertVerifiedRoster, targetsRoster } from './observations.mjs';

const endpoint = 'https://isolated.invalid/daemon/request/orgfs.members';
const request = (spaceId, method = 'POST', url = endpoint) => ({
  method: () => method, url: () => url, postDataJSON: () => ({ spaceId }),
});

test('only the target space and exact POST endpoint can lose the roster read', () => {
  assert.ok(targetsRoster(request('a'), endpoint, 'a'));
  for (const other of [request('b'), request('a', 'GET'), request('a', 'POST', endpoint + '.extra'),
    request('a', 'POST', endpoint.replace('isolated', 'other'))]) {
    assert.equal(targetsRoster(other, endpoint, 'a'), false);
  }
});

test('the roster must contain exactly the expected members of the selected organization', () => {
  const owner = { user: 'user:self', space_id: 'a' };
  const peer = { user: 'user:peer', space_id: 'a' };
  const verify = rows => assertRoster(rows, 'a', ['self', 'peer']);
  verify([peer, owner]);
  for (const rows of [[], [owner], [owner, owner], [owner, peer, peer],
    [owner, { ...peer, space_id: 'b' }], [owner, { ...peer, user: 'user:other' }]]) {
    assert.throws(() => verify(rows), assert.AssertionError);
  }
});

test('a successful transport alone cannot prove an initialized roster', () => {
  const owner = { user: 'user:self', space_id: 'a', uidRef: 'u.ou_1111111111111111' };
  const peer = { user: 'user:peer', space_id: 'a', uidRef: 'u.ou_2222222222222222' };
  const verify = response => assertVerifiedRoster(response, 'a', ['self', 'peer']);
  verify({ members: [owner, peer] });
  for (const identityError of ['MEMBERSHIP_NOT_INITIALIZED', 'MEMBER_REVOKED']) {
    assert.throws(() => verify({ identityError, members: [owner, peer] }), assert.AssertionError);
  }
  for (const uidRef of [undefined, '', 'other', owner.uidRef]) {
    assert.throws(() => verify({ members: [owner, { ...peer, uidRef }] }), assert.AssertionError);
  }
});

test('no stale confirmation, edit control or membership change can be overlooked', () => {
  const reads = ['org.list', 'org.network', 'orgfs.members', 'orgfs.spaces', 'orgfs.status', 'orgfs.ls'];
  assertSafe(reads, 0, 0);
  assert.throws(() => assertSafe(reads, 1, 0), assert.AssertionError);
  assert.throws(() => assertSafe(reads, 0, 1), assert.AssertionError);
  for (const method of ['org.remove', 'org.invite', 'orgfs.remove_member', 'orgfs.invite', 'orgfs.move',
    'org.join.confirm', 'org.authority.configure', 'agent.org.add', 'agent.org.remove']) {
    assert.throws(() => assertSafe([...reads, method], 0, 0), assert.AssertionError);
  }
});
