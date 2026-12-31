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

export function proveRecheck(expected, answer) {
  assert.equal(answer.ok, true);
  const page = answer.result;
  assert.equal(page.ok, true);
  assert.equal(page.conversationId, expected.document);
  assert.equal(page.legacyConversationId, expected.conversation);
  assert.equal(page.recordAvailable, true);
  assert.equal(page.pageCompleteness, 'complete');
  assert.equal(page.nextCursor, null);
  assert.ok(page.nextOlderCursor == null);
  const matching = page.entries.filter(row => row.messageId === expected.id);
  assert.equal(matching.length, 1);
  const [row] = matching;
  assert.equal(row.kind, 'message');
  assert.ok(!row.bodyOmitted);
  assert.equal(row.message, expected.text);
  assert.equal(row.from, expected.from);
  assert.equal(row.conversationId, expected.conversation);
  if (expected.to) assert.equal(row.to, expected.to);
}

export function proveRechecks(expected, answers) {
  assert.equal(answers.length, 2);
  for (const answer of answers) proveRecheck(expected, answer);
}

export function proveTask({ id, agent, reply }, turns, rows) {
  assert.deepEqual(turns.map(turn => turn.id), [id]);
  const linked = rows.filter(row => row.replyTo?.messageId === id && row.from === agent);
  assert.deepEqual(linked.map(row => row.messageId), [reply]);
  assert.ok(!linked[0].bodyOmitted && linked[0].message.trim());
}
