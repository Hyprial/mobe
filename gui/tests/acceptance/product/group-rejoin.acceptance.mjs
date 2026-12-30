import assert from 'node:assert/strict';
import test from 'node:test';
import * as checks from './group-rejoin.mjs';

const old = { account: 'user:peer', conversationId: 'room', organization: 'org',
  joinId: 'past', version: 'old', phase: 'left', available: false };
const fresh = { ...old, joinId: 'current', version: 'new', phase: 'rejoined', available: true };

test('a complete old status after delivery cannot be hidden by a subsequent good status', () => {
  for (const phase of ['left', 'removed']) {
    assert.equal(checks.admissionResult({ ...old, phase }, old, fresh), 'FAIL');
  }
  assert.equal(checks.admissionResult({ ...fresh, version: 'old' }, old, fresh), 'FAIL');
  assert.equal(checks.admissionResult({ ...fresh, joinId: 'past' }, old, fresh), 'FAIL');
  assert.equal(checks.admissionResult(fresh, old, fresh), 'PASS');
});

test('an unrelated status or incomplete view provides no evidence for the new admission', () => {
  for (const row of [null, { ...old, account: 'user:other' }, { ...fresh, organization: 'other' },
    { ...fresh, conversationId: 'another' }, { ...fresh, available: false }]) {
    assert.equal(checks.admissionResult(row, old, fresh), 'BLOCKED');
  }
});

test('sending cannot restore earlier messages or hide a missing or duplicated current post', () => {
  const markers = ['one', 'two', 'three', 'four', 'five'];
  checks.verifyVisiblePosts(['row four'], markers, false);
  checks.verifyVisiblePosts(['row four', 'row five'], markers, true);
  for (const rows of [['four', 'five', 'old two'], ['five'], ['four', 'four', 'five'], ['five', 'four']]) {
    assert.throws(() => checks.verifyVisiblePosts(rows, markers, true), { code: 'ERR_ASSERTION' });
  }
});
