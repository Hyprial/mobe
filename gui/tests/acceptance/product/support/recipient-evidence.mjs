import assert from 'node:assert/strict';

import { waitFor } from '../../support/home.mjs';
import { Unavailable } from './runtime.mjs';

export async function readTopics(read, topic) {
  for (let i = 0; i < 3; i++) {
    if (hasTopic(await read(), topic)) return true;
  }
  return false;
}

export async function evidence(predicate, label, timeout = 30_000) {
  try {
    await waitFor(predicate, label, timeout);
  } catch (error) {
    if (error.message === 'timed out waiting for ' + label) throw new Unavailable(label);
    throw error;
  }
}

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

export function verifyRecipients(rows, expected, text, counts, workers) {
  assert.deepEqual(rows.map(row => row.from).sort(), [...expected].sort());
  for (const row of rows) assert.equal(row.message.trim(), text);
  assert.ok(workers.Code && workers.Review && workers.Code !== workers.Review);
  for (const name of ['Code', 'Review']) {
    if (expected.includes(workers[name])) assert.ok(counts[name] > 0);
    else assert.equal(counts[name], 0);
  }
}

export function assertCurrentMembership(visible, history, hidden, current) {
  assert.ok(current && visible.includes(current) && history.includes(current));
  for (const id of hidden) {
    assert.ok(id && !visible.includes(id) && !history.includes(id));
  }
}

export function firstReply(rows, order) {
  const shown = order.map(id => rows.find(row => row.messageId === id)).filter(Boolean);
  assert.ok(rows.length && new Set(shown).size === rows.length && shown.length === rows.length);
  return shown[0];
}

export function acceptedPost(result, group) {
  assert.equal(result.ok, true);
  assert.equal(result.conversationId, group);
  assert.ok(result.messageId);
  assert.deepEqual(result.deliveries, [{ target: group, conversationId: group,
    messageId: result.messageId, accepted: true, queued: false }]);
}

export function hasTopic(calls, topic) {
  const call = calls.findLast(c => c.method === 'conversations.group.list' && c.params.groupId === topic.groupId);
  const result = call?.answer?.result;
  return call?.answer?.ok === true && result?.ok === true && result.groupId === topic.groupId &&
    result.conversations.some(row => row.groupId === topic.groupId && row.conversationId === topic.groupId) &&
    result.conversations.some(row => row.groupId === topic.groupId &&
      row.conversationId === topic.conversationId && row.title === topic.title);
}

export function currentPreview(calls, group) {
  const list = calls.findLast(c => c.method === 'conversations.list' &&
    !c.params.cursor && (!c.params.kinds || c.params.kinds.includes('group')));
  const directory = list?.answer?.result;
  if (!list?.answer?.ok || directory?.ok !== true || directory.recordAvailable === false ||
      directory.nextCursor !== null || !directory.conversations.some(row =>
        row.kind === 'group' && row.conversationId === group)) return;
  const read = calls.findLast(c => c.method === 'conversations.unread.list' &&
    (!c.params.conversationIds || c.params.conversationIds.includes(group)));
  if (!read?.answer?.ok) return;
  return read.answer.result.items.find(row => row.conversationId === group)?.preview;
}

function validHistoryCursors(result, params) {
  const token = value => typeof value === 'string' && value.length > 0;
  if (result.headCursor != null && !token(result.headCursor)) return false;
  if (result.nextCursor === null) return true;
  return params.mode === 'after' && token(result.nextCursor) && result.nextCursor !== params.cursor &&
    result.entries.length > 0;
}

export function historyReady(calls, group, current) {
  const reads = calls.filter(c => c.method === 'conversations.history' && c.params.conversationId === group);
  for (const { answer } of reads) {
    if (!answer?.ok || !answer.result?.ok) continue;
    assert.equal(answer.result.conversationId, group);
    for (const row of answer.result.entries ?? []) assert.equal(row.conversationId, group);
  }
  if (reads.some(c => !c.answer)) return false;
  const ranges = new Map();
  let cursor;
  let pending = false;
  let found = false;
  let started = false;
  for (const { params, answer } of reads) {
    const result = answer.result;
    const after = params.mode === 'after';
    if (!after) {
      started = false;
      found = false;
      pending = false;
      cursor = undefined;
      ranges.clear();
      if (params.cursor || (params.mode !== undefined && params.mode !== 'tail')) continue;
    }
    const valid = answer.ok === true && result?.ok === true && result.conversationId === group &&
      result.recordAvailable === true && result.pageCompleteness === 'complete' &&
      result.mode === params.mode && Array.isArray(result.entries) && validHistoryCursors(result, params) &&
      (params.mode === 'tail' ? result.nextOlderCursor === null : result.nextOlderCursor == null) &&
      result.entries.every(row => row.conversationId === group);
    const end = result?.nextCursor ?? result?.headCursor;
    if (after && (!started || !cursor || params.cursor !== cursor)) {
      if (valid && end && ranges.get(params.cursor) === end) continue;
      pending = true;
      continue;
    }
    if (!valid || (after && result.nextCursor && ranges.has(result.nextCursor))) {
      pending = true;
      continue;
    }
    if (after && end) ranges.set(params.cursor, end);
    started = true;
    pending = result.nextCursor !== null;
    if (result.entries.some(row => row.messageId === current)) found = true;
    if (!after || result.entries.length || pending) cursor = result.nextCursor ?? result.headCursor ?? cursor;
  }
  return started && !pending && found;
}

export function probeHistory(probe, visible, read, group, hidden, current, timeout) {
  return probe('history', async () => {
    await evidence(async () => {
      const shown = await visible();
      const calls = read();
      const history = calls.filter(c => c.method === 'conversations.history' &&
        c.params.conversationId === group && c.answer?.ok)
        .flatMap(c => c.answer.result?.entries ?? []).map(row => row.messageId);
      for (const id of hidden) assert.ok(id && !shown.includes(id) && !history.includes(id));
      const ready = historyReady(calls, group, current);
      if (!current || !ready || !shown.includes(current)) return false;
      assertCurrentMembership(shown, history, hidden, current);
      return true;
    }, 'new membership history', timeout);
  });
}

export function verifiedEmptySearch(status, query, keyword) {
  return status === 'empty' && keyword.length > 0 && query === keyword;
}
