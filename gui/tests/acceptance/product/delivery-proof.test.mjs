// @vitest-environment node
import { expect, it } from 'vitest';
import { sameOperation, verifyAttempts, verifyMissingSend } from './delivery-proof.mjs';

const original = { message: 'draft', to: ['user:b'], conversationId: 'c', idempotencyKey: 'op' };
const query = { operationKey: 'op' };
const accepted = { status: 'accepted', commandId: 'op', conversationId: 'c', messageId: 'm' };
const expected = { target: 'user:b', text: 'draft', conversationId: 'c', messageId: 'm' };

it('F12.02 allows abandoning only the first operation with a confirmed missing record', () => {
  const missing = { status: 'unknown', reason: 'not-found' };
  verifyMissingSend(original, [query], missing, expected);
  expect(() => verifyMissingSend(original, [{ operationKey: 'other' }], missing, expected)).toThrow();
});

it.each([
  { status: 'unknown', reason: 'unavailable' },
  { status: 'unknown', reason: 'invalid-record' },
  { status: 'unknown' },
  { status: 'accepted', reason: 'not-found' },
])('F12.02 refuses to abandon the operation after %o', result => {
  expect(() => verifyMissingSend(original, [query], result, expected)).toThrow();
});

it('checks each key-only lookup against the actual send and its receipt', () => {
  sameOperation(original, [query, query], accepted, expected);
});
it.each([{}, { operationKey: 'other' }, { ...query, target: 'user:b' }, { idempotencyKey: 'op' }])(
  'rejects a mismatched or legacy lookup', bad => {
    expect(() => sameOperation(original, [query, bad, query], accepted, expected)).toThrow();
  },
);
it.each(Object.keys(accepted))('requires a matching receipt with %s', key => {
  expect(() => sameOperation(original, [query], { ...accepted, [key]: 'other' }, expected)).toThrow();
});
it.each([{ message: 'changed' }, { to: ['user:a'] }, { conversationId: 'another' }, { idempotencyKey: '' }])(
  'rejects a changed send before checking its lookup', bad => {
    expect(() => sameOperation({ ...original, ...bad }, [query], accepted, expected)).toThrow();
  },
);
it('requires the original draft and counts attempts from before the first click', () => {
  const retry = { ...original, idempotencyKey: 'retry' };
  verifyAttempts([original], 1, 'draft', expected);
  verifyAttempts([original, retry], 2, 'draft', expected);
  expect(() => verifyAttempts([original, retry], 1, 'draft', expected)).toThrow();
  expect(() => verifyAttempts([original], 1, '', expected)).toThrow();
  expect(() => verifyAttempts([original, original], 2, 'draft', expected)).toThrow();
});
