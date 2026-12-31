import assert from 'node:assert/strict';
import test from 'node:test';
import { confirmed, freshReceipt, historyRefused, reconciled, signedOut } from './evidence.mjs';

const receipt = {
  state: 'completed', loggedOut: true, operationId: 'logout-one', receiptId: 'receipt-one',
};
const accepted = { ...receipt, ok: true, state: 'accepted', loggedOut: false };
const operation = { ...receipt, kind: 'logout', failure: null };
const loggedOut = { ok: true, authenticated: false, owner: null, phase: 'bootstrap' };

test('a replay of the first logout cannot be counted as a second confirmed dispatch', () => {
  const previous = { key: 'key-one', operation: receipt.operationId, receipt: receipt.receiptId };
  const next = { operationId: 'logout-two', receiptId: 'receipt-two' };
  assert.equal(freshReceipt(previous, 'key-two', next), true);
  assert.equal(freshReceipt(previous, previous.key, next), false);
  assert.equal(freshReceipt(previous, 'key-two', { ...next, operationId: previous.operation }), false);
  assert.equal(freshReceipt(previous, 'key-two', { ...next, receiptId: previous.receipt }), false);
  assert.equal(freshReceipt(previous, '', next), false);
  assert.equal(freshReceipt(previous, 'key-two', {}), false);
});

test('acceptance of a request cannot substitute for a matching, completed logout receipt', () => {
  assert.ok(confirmed(accepted, operation));
  assert.ok(confirmed({ ...receipt, ok: true }, null));
  for (const change of [
    { operationId: 'another' }, { receiptId: 'stale' }, { kind: 'login' }, { state: 'unknown' },
    { state: 'accepted' }, { loggedOut: false }, { failure: { reason: 'ownership-lost' } },
  ]) assert.equal(confirmed(accepted, { ...operation, ...change }), false);
  assert.equal(confirmed(accepted, null), false);
  assert.equal(confirmed({ ...accepted, ok: false }, operation), false);
});

test('old history must be explicitly refused because this home now requires login', () => {
  const refusal = {
    code: 'ACCOUNT_REQUIRED', data: { method: 'conversations.history', phase: 'bootstrap', reason: 'ACCOUNT_REQUIRED' },
  };
  assert.ok(historyRefused(refusal));
  for (const value of [null, { code: 'TIMEOUT' }, { ...refusal, code: 'METHOD_NOT_FOUND' },
    { ...refusal, data: { ...refusal.data, method: 'agent.list' } },
    { ...refusal, data: { ...refusal.data, phase: 'serving' } },
    { ...refusal, data: { ...refusal.data, reason: 'transport' } },
  ]) assert.equal(historyRefused(value), false);
});

test('only the guest state confirmed by the desktop status read resolves a missing response', () => {
  assert.ok(signedOut(loggedOut));
  for (const change of [{ ok: false }, { owner: 'previous' }, { authenticated: true },
    { authenticated: undefined }, { phase: 'serving' }]) assert.equal(signedOut({ ...loggedOut, ...change }), false);
  const evidence = {
    committed: true, lost: true, held: true, checked: true, protected: true, welcome: true,
    refreshed: true, noDuplicate: true, noWrites: true,
  };
  assert.ok(reconciled(evidence));
  for (const key of Object.keys(evidence)) {
    assert.equal(reconciled({ ...evidence, [key]: false }), false);
    assert.equal(reconciled({ ...evidence, [key]: undefined }), false);
  }
});
