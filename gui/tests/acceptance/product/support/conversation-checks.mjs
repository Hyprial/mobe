import assert from 'node:assert/strict';
import { historyId } from '../../../../scripts/user-dm-acceptance.mjs';

export function checkPosted(info, expected, { params, result }, row) {
  assert.equal(params.conversationId, info.group);
  assert.equal(params.replyTo, expected.quote?.messageId);
  assert.deepEqual(params.mentions ?? [], expected.mentions);
  assert.equal(result.actingPrincipal, 'user:' + info.uidB);
  assert.equal(params.message, expected.text);
  assert.equal(result.conversationId, info.group);
  assert.equal(row.messageId, result.messageId);
  assert.equal(row.conversationId, info.group);
  assert.equal(row.from, 'user:' + info.uidB);
  if (row.author !== undefined) assert.equal(row.author, row.from);
  assert.equal(row.message, expected.text);
  assert.deepEqual(row.replyTo, expected.quote);
}

export function checkQuotePreview(previews, quote, name) {
  assert.deepEqual(previews, quote
    ? [{ id: quote.messageId, name, excerpt: quote.excerpt }]
    : []);
}

export function receivedPage(info, side, calls, receipt) {
  const writer = side === 'A' ? 'B' : 'A';
  const success = method => calls.filter(c => c.method === method && c.answer?.ok);
  const heads = success('conversations.list').flatMap(c => c.answer.result.conversations);
  for (const call of success('conversations.history')) {
    const page = call.answer.result;
    if (historyId(info, side, writer, heads, [page], receipt.messageId) !== receipt.messageId) continue;
    assert.ok(call.params.conversationId);
    assert.equal(call.params.conversationId, page.conversationId);
    assert.equal(page.legacyConversationId, receipt.conversationId);
    return page;
  }
}

const marks = (calls, group, id) => calls.filter(c => c.method === 'conversations.read.mark' &&
  c.params.conversationId === group && c.params.throughMessageId === id);

export function beforeOpen(calls, group, id) {
  assert.equal(marks(calls, group, id).length, 0);
  return calls.length;
}

export function readConfirmed(calls, group, id, since) {
  const [call] = marks(calls.slice(since), group, id);
  if (!call?.answer) return false;
  assert.equal(call.answer.ok, true);
  assert.equal(call.answer.result.conversationId, group);
  assert.equal(call.answer.result.lastReadMessageId, id);
  assert.equal(call.answer.result.unreadCount, 0);
  return true;
}
