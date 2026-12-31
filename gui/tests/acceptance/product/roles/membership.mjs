import assert from 'node:assert/strict';
import { assertRoster } from '../roster/observations.mjs';

export function validateLab({ peers, org, spaceId }) {
  assert.ok(spaceId && org === 'group-' + spaceId);
  assert.deepEqual(peers.map(peer => peer.role), ['owner', 'member', 'member']);
  for (const field of ['account', 'root', 'device']) {
    const values = peers.map(peer => peer[field]);
    assert.ok(values.every(value => typeof value === 'string' && value.trim().length > 0));
    assert.equal(new Set(values).size, 3);
  }
}

export function assertAccess(lab, actor, { login, self, orgs, spaces, roster }) {
  const { org, spaceId, peers } = lab;
  assert.ok(login.authenticated && login.deviceReady && !login.loginExpired && login.owner === actor.account);
  assert.ok(self?.owner === actor.account && self.deviceId === actor.device);
  const current = orgs.filter(row => row.current);
  assert.equal(current.length, 1);
  const [entry] = current;
  assert.ok(entry.name && entry.org === org && entry.spaceId === spaceId && entry.role === actor.role);
  assert.equal(entry.state, 'active');
  const owned = spaces.filter(row => row.space_id === spaceId);
  assert.equal(owned.length, 1);
  assert.equal(owned[0].owner, 'user:' + peers[0].account);
  assert.ok(!roster.identityError);
  assertRoster(roster.members, spaceId, peers.map(peer => peer.account));
  const rows = roster.members.map(row => [row.user, row.uidRef, row.mode]).sort(([a], [b]) => a.localeCompare(b));
  return { name: entry.name, rows };
}

export function assertPreview(lab, target, params, result) {
  assert.deepEqual(params, { org: lab.org, user: 'user:' + target.account });
  assert.ok(result.org === lab.org && result.spaceId === lab.spaceId && result.user === params.user);
  assert.equal(result.phase, 'pending-confirmation');
  assert.equal(result.confirmed, false);
  assert.deepEqual(result.deviceIds, [target.device]);
}

export function denied(error) {
  try {
    return JSON.parse(error.message)?.code === 'ORG_ACTION_NOT_AUTHORIZED';
  } catch (bad) {
    if (bad instanceof SyntaxError) return false;
    throw bad;
  }
}
