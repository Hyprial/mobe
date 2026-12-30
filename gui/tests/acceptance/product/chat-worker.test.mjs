import assert from 'node:assert/strict';
import { test } from 'vitest';
import { identify, verifiedReply, observedUsage } from './chat-worker.mjs';

function sample() {
  return {
    actors: [{ actor: 'helper', agentId: 'a.test', uri: 'agent:owner:device:a.test' }],
    targets: [{ agentId: 'a.test', targetUri: 'agent:owner:device:a.test' }],
    users: [{ status: 'local-inbox', targetUri: 'user:owner' }],
  };
}

const resolve = data => identify(data, 'helper', 'agent:owner:device:a.test', 'user:owner');

test('only the launched worker and paired local inbox are selected', () => {
  const data = sample();
  data.actors.push({ actor: 'other' });
  data.users.push({ status: 'offline' });
  data.targets.push({ agentId: 'a.other' });
  assert.deepEqual(resolve(data), { inbox: 'user:owner', target: 'agent:owner:device:a.test' });
});

for (const key of ['actors', 'users', 'targets']) {
  test('missing or duplicate ' + key + ' cannot start the exchange', () => {
    const data = sample();
    data[key].push({ ...data[key][0] });
    assert.throws(() => resolve(data), assert.AssertionError);
    data[key] = [];
    assert.throws(() => resolve(data), assert.AssertionError);
  });
}

for (const [key, field] of [
  ['actors', 'uri'], ['actors', 'actor'], ['actors', 'agentId'], ['targets', 'targetUri'],
  ['targets', 'agentId'], ['users', 'status'], ['users', 'targetUri'],
]) {
  test('unrelated ' + key + ' ' + field + ' is rejected', () => {
    const data = sample();
    data[key][0][field] = 'different';
    assert.throws(() => resolve(data), assert.AssertionError);
  });
}

test('a failed delivery, absent acknowledgment or different parent cannot count as an answer', () => {
  const reply = { id: 'r', original: 'm', ack: true };
  assert.equal(verifiedReply({ reply }, 'm'), reply);
  for (const value of [{ failed: true, reply }, {}, { reply: null },
    ...[{ ack: false }, { id: 'm' }, { id: '' }, { original: 'other' }].map(delta => ({ reply: { ...reply, ...delta } }))]) {
    assert.throws(() => verifiedReply(value, 'm'), assert.AssertionError);
  }
});

test('only a count from the local scripted provider can document this controlled exchange', () => {
  const usage = { model: 'mobe-e2e-local/e2e-model', requests: 3 };
  assert.equal(observedUsage(usage), usage);
  for (const requests of [0, -1, undefined, 3.5, '3', Infinity]) {
    assert.throws(() => observedUsage({ ...usage, requests }), assert.AssertionError);
  }
  assert.throws(() => observedUsage({ ...usage, model: 'external' }), assert.AssertionError);
  assert.throws(() => observedUsage(null), assert.AssertionError);
});
