import assert from 'node:assert/strict';
import test from 'node:test';
import { accepts, confirmedMembership, permittedAttempt, verified } from './evidence.mjs';

test('a selected roster confirms the present seat without attributing it to the lost invitation', () => {
  assert.match('已核实所选组织的当前成员资格，原邀请结果仍未知。', confirmedMembership);
  for (const text of ['已加入组织，已核实当前账号和设备的成员资格。', '已加入', '待核实，暂时无法确认成员资格。',
    '已核实所选组织的当前成员资格，原邀请已成功。']) {
    assert.doesNotMatch(text, confirmedMembership);
  }
});

const fixture = { owner: 'alice', member: 'bob', org: 'group-target', spaceId: 'target', device: 'b0',
  existing: 'group-existing', ownerUid: 'u.first', memberUid: 'u.second' };
const steps = ['connect-inviter', 'join-org', 'register-device', 'connect-members'].map(kind => ({ kind, ok: true }));
const receipt = { ok: true, result: { org: fixture.org, spaceId: fixture.spaceId, steps } };
const row = (user, uidRef) => ({ user: 'user:' + user, uidRef, space_id: 'target' });
const members = [row('alice', 'u.first'), row('bob', 'u.second')];
const snapshot = {
  login: { authenticated: true, deviceReady: true, owner: 'bob', loginExpired: false },
  list: [{ org: fixture.org, spaceId: fixture.spaceId, role: 'member', state: 'active' },
    { org: fixture.existing, spaceId: 'existing', role: 'member', state: 'active' }],
  self: { owner: 'bob', deviceId: 'b0' }, authority: { members }, local: { members: [...members].reverse() },
};

test('only a final successful receipt for this exact target can be dropped', () => {
  assert.ok(accepts(receipt, fixture));
  for (const body of [null, { ...receipt, ok: false }, { code: 'REQUEST_PENDING' },
    { ok: true, result: { ...receipt.result, steps: [] } },
    { ok: true, result: { ...receipt.result, steps: steps.toReversed() } },
    { ok: true, result: { ...receipt.result, steps: [...steps.slice(0, 3), { ...steps[3], ok: false }] } },
    { ok: true, result: { ...receipt.result, spaceId: 'decoy' } },
    { ok: true, result: { ...receipt.result, org: 'group-other' } }]) {
    assert.ok(!accepts(body, fixture));
  }
});

test('only the current successful reply may be interrupted at the response stage', async () => {
  const { receiptAction } = await import('./evidence.mjs');
  const link = 'current';
  const request = { method: 'POST', postData: JSON.stringify({ link }) };
  const event = { request, responseStatusCode: 200 };
  const target = { ...fixture, link };
  const read = value => ({ body: JSON.stringify(value), base64Encoded: false });
  const success = read(receipt);
  assert.equal(receiptAction(event, success, target), 'drop');
  assert.equal(receiptAction(event, {
    body: Buffer.from(success.body).toString('base64'), base64Encoded: true,
  }, target), 'drop');
  assert.equal(receiptAction(event, read({ ok: false, code: 'REQUEST_PENDING' }), target), 'pending');
  assert.equal(receiptAction(event, read({ ok: false, code: 'MEMBER_REVOKED' }), target), 'reject');
  assert.equal(receiptAction(event, read({ ...receipt, result: { ...receipt.result, org: 'other' } }), target), 'reject');
  for (const change of [
    { responseStatusCode: 409 }, { responseErrorReason: 'Failed' },
    { request: { ...request, method: 'GET' } }, { request: { ...request, postData: '{}' } },
    { request: { ...request, postData: JSON.stringify({ link: 'old' }) } },
  ]) assert.notEqual(receiptAction({ ...event, ...change }, success, target), 'drop');
  assert.throws(() => receiptAction(event, { body: 'not-json', base64Encoded: false }, target), SyntaxError);
});

test('only an explicit pending reply can lead to another attempt with this same input', () => {
  const initial = { attempts: 0, busy: false, lost: false, pending: false };
  const repeated = { ...initial, attempts: 1 };
  const allowed = state => permittedAttempt(state, { link: 'current' }, 'current');
  assert.ok(allowed(initial) && allowed({ ...repeated, pending: true }));
  for (const state of [repeated, { ...repeated, pending: true, busy: true },
    { ...repeated, pending: true, lost: true }]) assert.ok(!allowed(state));
  assert.ok(!permittedAttempt(initial, { link: 'stale' }, 'current'));
});

test('an unrelated membership or a stale, mismatched or duplicate seat cannot prove admission', () => {
  assert.ok(verified(snapshot, fixture));
  for (const local of [{ members: [] }, { identityError: 'ROLLBACK', members },
    { members: [members[0], row('bob', '')] }, { members: [members[0], row('bob', 'u.wrong')] },
    { members: [members[0], row('bob', 'u.first')] }, { members: [...members, members[1]] },
    { members: [members[0], { ...members[1], space_id: 'elsewhere' }] }]) {
    assert.ok(!verified({ ...snapshot, local }, fixture));
  }
  assert.ok(!verified({ ...snapshot, local: { members: [members[0], row('bob', 'u.first')] },
    authority: { members: [members[0], row('bob', 'u.first')] } }, fixture));
  for (const list of [[], [snapshot.list[0]], [...snapshot.list, snapshot.list[0]],
    [{ ...snapshot.list[0], state: 'left' }, snapshot.list[1]],
    [{ ...snapshot.list[0], org: 'group-decoy' }, snapshot.list[1]]]) {
    assert.ok(!verified({ ...snapshot, list }, fixture));
  }
});

test('two identically misbound rosters cannot prove the identity of the applicant', () => {
  for (const wrong of [[row('alice', 'u.second'), row('bob', 'u.first')], [members[0], row('bob', 'u.third')]]) {
    assert.ok(!verified({ ...snapshot, local: { members: wrong }, authority: { members: wrong } }, fixture));
  }
});

test('roster verification cannot silently send, grant access or alter a group', async () => {
  const { readOnly } = await import('./evidence.mjs');
  assert.ok(readOnly(['org.list', 'org.network', 'orgfs.members']));
  for (const method of ['conversations.create', 'message.send', 'service.grant', 'network.expose',
    'conversations.members.add', 'conversations.post', 'org.join', 'org.request']) assert.ok(!readOnly([method]));
});

test('a different device or a lost session must never settle the result', () => {
  for (const self of [null, { ...snapshot.self, owner: 'eve' }, { ...snapshot.self, deviceId: 'b1' }]) {
    assert.ok(!verified({ ...snapshot, self }, fixture));
  }
  for (const login of [{ loginExpired: true }, { authenticated: false }, { owner: 'eve' }, { deviceReady: false }]) {
    assert.ok(!verified({ ...snapshot, login: { ...snapshot.login, ...login } }, fixture));
  }
});
