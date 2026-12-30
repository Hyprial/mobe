import assert from 'node:assert/strict';

export function repliesFor(entries, question) {
  const replies = new Map();
  for (const row of entries) {
    if (row.replyTo?.messageId !== question) continue;
    assert.ok(row.messageId && row.messageId !== question);
    if (replies.has(row.messageId)) assert.deepEqual(replies.get(row.messageId), row);
    replies.set(row.messageId, row);
  }
  return [...replies.values()];
}

export function verifyRecipients(rows, expected, text, counts) {
  assert.deepEqual(rows.map(row => row.from).sort(), [...expected].sort());
  for (const row of rows) assert.equal(row.message.trim(), text);
  assert.ok(counts.Code > 0);
  if (expected.length === 2) assert.ok(counts.Review > 0);
  else assert.equal(counts.Review, 0);
}

export function assertCurrentMembership(visible, history, hidden, current) {
  assert.ok(current && visible.includes(current) && history.includes(current));
  for (const id of hidden) {
    assert.ok(id && !visible.includes(id) && !history.includes(id));
  }
}
