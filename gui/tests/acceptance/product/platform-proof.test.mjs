import { expect, test } from 'vitest';
import { canExercise, matchesAuthorization, matchesSetup, stoppedOnly, readPermissions } from './platform-proof.mjs';

const required = ['message-send', 'receive-p2p', 'receive-group-mention'];
const observed = { adapter: 'created-app', appId: 'app', state: 'authorized', capabilities: required, missingCapabilities: [] };
const list = ['im:message', 'im:message.group_at_msg:readonly'];
const after = { granted: true, accepted: 1, scopeReads: 1, tenantScopes: list };

for (const name of ['created-app', 'existing-app']) {
  const proof = (record, before, receipt) => readPermissions(record, name, 'app', before, receipt);
  const status = { ...observed, adapter: name };
  test(name + ' requires a fresh permission read after approval with both tenant scopes', () => {
    expect(proof(status, 0, after)).toBe(true);
    expect(proof(status, 1, after)).toBe(false);
    expect(proof(status, 0, { ...after, scopeReads: 0 })).toBe(false);
  });
  for (const [scenario, wrong] of Object.entries({
    'missing permission': { tenantScopes: list.slice(0, 1) },
    'extra permission': { tenantScopes: [...list, 'im:message.group_msg'] },
    'duplicate permission': { tenantScopes: [list[0], list[0]] },
    'no query': { tenantScopes: [] }, 'no decision': { accepted: 0 },
  })) {
    test(name + ' rejects ' + scenario, () => expect(proof(status, 0, { ...after, ...wrong })).toBe(false));
  }
  test(name + ' must see the capabilities returned by the daemon', () => {
    for (const change of [{ state: 'unknown' }, { appId: 'wrong' }, { adapter: 'other' }, { missingCapabilities: ['receive-p2p'] },
      { capabilities: [] }, { capabilities: required.slice(0, 2) }, { capabilities: undefined }]) {
      expect(proof({ ...status, ...change }, 0, after)).toBe(false);
    }
  });
}

const row = { name: 'new', provider: 'lark', configured: true, desired: false, processRunning: false, online: false };
const connected = { adapter: 'new', provider: 'lark', operationId: 'one', kind: 'add', status: 'succeeded',
  configured: true, reloaded: true, appId: 'test' };
const refused = { adapter: 'new', provider: 'lark', operationId: 'two', kind: 'add', status: 'denied', configured: false };

test('verify the scoped permission observation after each explicit authorization', () => {
  const receipt = { adapter: 'test', operationId: 'x', kind: 'authorization', provider: 'lark', status: 'succeeded' };
  const granted = { adapter: 'test', appId: 'application', state: 'authorized', missingCapabilities: [] };
  const observe = (authorization, op = receipt) => matchesAuthorization({ ...op, authorization }, 'test', 'application', op.status);
  expect(observe(granted)).toBe(true);
  expect(observe({ ...granted, state: 'unauthorized' }, { ...receipt, status: 'denied' })).toBe(true);
  expect(observe(granted, { ...receipt, status: 'denied' })).toBe(false);
  expect(observe(granted, { ...receipt, kind: 'add' })).toBe(false);
  expect(observe({ ...granted, appId: 'other' })).toBe(false);
  expect(observe({ ...granted, adapter: 'other' })).toBe(false);
  expect(observe({ ...granted, state: 'unconfirmed' })).toBe(false);
  expect(observe({ ...granted, missingCapabilities: ['message-send'] })).toBe(false);
  expect(observe(undefined)).toBe(false);
});

test('a single installed offline app without a connection or a delivery', () => {
  expect(stoppedOnly([row], 'new', { closed: true, sent: 0, endpoints: 0 })).toBe(true);
  expect(matchesSetup(connected, 'new', 'succeeded', 'test')).toBe(true);
  expect(matchesSetup(refused, 'new', 'denied')).toBe(true);
  expect(canExercise('http://127.0.0.1:3399')).toBe(true);
});

test.each(['http://localhost:3000', 'https://example.invalid', 'http://127.0.0.1:3000/extra',
  'http://127.0.0.1:3000@other.invalid', 'http://127.0.0.1', undefined])('rejects a non-fixture origin %s', value => {
  expect(canExercise(value)).toBe(false);
});

test.each([{ operationId: '' }, { configured: false }, { reloaded: false }, { provider: 'other' },
  { status: 'starting' }, { adapter: 'other' }, { appId: 'another' }, { kind: 'authorize' }])
('wrong receipt %o', change => {
  expect(matchesSetup({ ...connected, ...change }, 'new', 'succeeded', 'test')).toBe(false);
});

test.each([{ status: 'cancelled' }, { configured: true }, { appId: 'test' }, { operationId: null }])
('denial must not configure an app or accept the wrong terminal state %o', change => {
  expect(matchesSetup({ ...refused, ...change }, 'new', 'denied')).toBe(false);
});

test.each([[[]], [[row, row]], [[{ ...row, provider: 'other' }]], [[{ ...row, name: 'other' }]],
  [[{ ...row, online: true }]], [[{ ...row, desired: true }]], [[{ ...row, processRunning: true }]],
  [[{ ...row, configured: false }]], [[row], { closed: false }], [[row], { endpoints: 1 }], [[row], { sent: 1 }]])
('must not start or deliver %o', (rows, sample) => {
  expect(stoppedOnly(rows, 'new', { closed: true, sent: 0, endpoints: 0, ...sample })).toBe(false);
});
