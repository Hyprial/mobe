import assert from 'node:assert/strict';

function checkSend(original, expected) {
  assert.ok(original.idempotencyKey && original.conversationId && original.message);
  assert.deepEqual(original.to, [expected.target]);
  assert.equal(original.conversationId, expected.conversationId);
  assert.equal(original.message, expected.text);
}

export function verifyAttempts(writes, count, draft, expected) {
  assert.equal(draft, expected.text);
  assert.equal(writes.length, count);
  for (const write of writes) checkSend(write, expected);
  assert.equal(new Set(writes.map(write => write.idempotencyKey)).size, count);
}

export function checkQueries(original, lookups, expected) {
  checkSend(original, expected);
  assert.ok(lookups.length > 0);
  for (const lookup of lookups) assert.deepEqual(lookup, { operationKey: original.idempotencyKey });
}

export function verifyMissingSend(original, lookups, result, expected) {
  checkQueries(original, lookups, expected);
  assert.equal(result.status, 'unknown');
  assert.equal(result.reason, 'not-found');
}

export function sameOperation(original, lookups, accepted, expected) {
  checkQueries(original, lookups, expected);
  assert.equal(accepted.status, 'accepted');
  assert.equal(accepted.commandId, original.idempotencyKey);
  assert.equal(accepted.conversationId, original.conversationId);
  assert.ok(accepted.messageId);
  assert.equal(accepted.messageId, expected.messageId);
}
