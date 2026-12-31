import assert from 'node:assert/strict';
import test from 'node:test';
import { controlSeat } from './control.mjs';

const peer = { account: 'control' };
const group = { id: 'original', org: 'first', join: 'initial' };
const row = { account: 'user:control', conversationId: group.id, organization: group.org,
  joinId: group.join, available: true, phase: 'member' };
const removed = { ...row, available: false, phase: 'removed' };
const classify = items => controlSeat(items, group, peer);

test('only confirmed loss of the exact control admission is a failure', () => {
  assert.equal(classify([row]), 'PASS');
  assert.equal(classify([removed]), 'FAIL');
  assert.equal(classify([{ ...removed, phase: 'left' }]), 'FAIL');
  for (const change of [{ joinId: 'other' }, { organization: null }, { account: 'user:other' },
    { conversationId: 'other' }, { available: true }, { phase: 'verifying' }, { phase: 'unverified' }]) {
    assert.equal(classify([{ ...removed, ...change }]), 'BLOCKED');
  }
  for (const items of [null, [], [row, removed]]) assert.equal(classify(items), 'BLOCKED');
});
