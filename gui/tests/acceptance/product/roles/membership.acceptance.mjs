import assert from 'node:assert/strict';
import test from 'node:test';
import { assertAccess, assertPreview, denied, validateLab } from './membership.mjs';

const peers = ['one', 'two', 'three'].map((account, i) => ({
  account, role: i ? 'member' : 'owner', device: 'device-' + i, root: '/participant-' + i,
}));
const [owner, member, target] = peers;
const lab = { peers, org: 'group-a', spaceId: 'a' };
const view = {
  login: { authenticated: true, deviceReady: true, loginExpired: false, owner: member.account },
  orgs: [{ org: lab.org, spaceId: 'a', name: 'project', current: true, state: 'active', role: 'member' }],
  self: { owner: member.account, deviceId: member.device },
  spaces: [{ space_id: 'a', owner: 'user:one' }],
  roster: { members: peers.map(peer => ({ user: 'user:' + peer.account, space_id: 'a' })) },
};

test('one organization with three independent roots, devices and role assignments', () => {
  validateLab(lab);
  const invalid = overrides => assert.throws(() => validateLab({ ...lab, ...overrides }), assert.AssertionError);
  for (const key of ['account', 'device', 'root', 'role']) {
    invalid({ peers: [owner, { ...member, [key]: owner[key] }, target] });
  }
  invalid({ peers: [owner, member] });
  invalid({ spaceId: 'b' });
});

test('the ordinary account must read the right organization, role and complete roster', () => {
  assert.equal(assertAccess(lab, member, view).name, 'project');
  const changed = { ...view.orgs[0], role: 'owner' };
  for (const bad of [
    { login: { ...view.login, loginExpired: true } }, { login: { ...view.login, owner: owner.account } },
    { orgs: [changed] }, { orgs: [{ ...view.orgs[0], current: false }] },
    { orgs: [{ ...view.orgs[0], spaceId: 'elsewhere' }] },
    { self: { ...view.self, deviceId: owner.device } }, { spaces: [{ space_id: 'a', owner: 'user:two' }] },
    { roster: { ...view.roster, identityError: 'unconfirmed' } },
    { roster: { members: view.roster.members.slice(0, 2) } },
    { roster: { members: view.roster.members.map(r => ({ ...r, space_id: 'b' })) } },
  ]) assert.throws(() => assertAccess(lab, member, { ...view, ...bad }), assert.AssertionError);
});

test('only a preview for the selected member can establish management permission', () => {
  const params = { org: lab.org, user: 'user:three' };
  const reply = { ...params, spaceId: lab.spaceId, phase: 'pending-confirmation',
    confirmed: false, deviceIds: [target.device] };
  const verify = (sent, result) => assertPreview(lab, target, sent, result);
  verify(params, reply);
  assert.throws(() => verify({ ...params, confirmed: true }, reply), assert.AssertionError);
  for (const change of [{ phase: 'complete' }, { confirmed: true }, { org: 'group-b' }, { user: 'user:two' },
    { deviceIds: [member.device] }, { deviceIds: [target.device, member.device] }]) {
    assert.throws(() => verify(params, { ...reply, ...change }), assert.AssertionError);
  }
});

test('a missing response, a transport failure or an invalid target never proves role denial', () => {
  const failure = code => new Error(JSON.stringify({ code }));
  assert.ok(denied(failure('ORG_ACTION_NOT_AUTHORIZED')));
  for (const code of ['UNAVAILABLE', 'MEMBERSHIP_NOT_INITIALIZED', 'INVALID_ARGUMENT', 'LAST_AUTHORITY_REFUSED']) {
    assert.equal(denied(failure(code)), false);
  }
  assert.equal(denied(new Error('no response')), false);
});
