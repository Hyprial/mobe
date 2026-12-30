import assert from 'node:assert/strict';

export function sameOperation(original, lookups, accepted) {
  assert.ok(original.idempotencyKey && original.conversationId && original.message);
  assert.deepEqual(original.to, [lookups[0]?.target]);
  assert.ok(lookups.length > 0);
  for (const lookup of lookups) {
    assert.equal(lookup.target, original.to[0]);
    assert.equal(lookup.conversationId, original.conversationId);
    assert.equal(lookup.text, original.message);
    assert.equal(lookup.idempotencyKey, original.idempotencyKey);
  }
  assert.equal(accepted.status, 'accepted');
  assert.equal(accepted.commandId, original.idempotencyKey);
  assert.equal(accepted.conversationId, original.conversationId);
  assert.ok(accepted.messageId);
}
