// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { evaluate } from './support/runtime.mjs';
import { checkJourneys } from './support/registration.mjs';

import {
  acceptedPost, assertCurrentMembership, currentPreview, firstReply, hasTopic,
  evidence, historyReady, probeHistory, readTopics, repliesFor, verifyRecipients, verifiedEmptySearch,
} from './support/recipient-evidence.mjs';

describe('conversation release coverage', () => checkJourneys({
  'F12.01': ['message-drafts', 'isolation', 'account-switch', 'no-send'],
  'F12.10': ['multi-mention', 'single-reply', 'unavailable'],
  'F13.03': ['revoked-search', 'preview', 'saved', 'history'],
}));

it('counts distinct linked replies and rejects duplicated or misdirected work', () => {
  const code = { from: 'c', messageId: '1', message: 'ok', replyTo: { messageId: 'task' } };
  const review = { ...code, from: 'r', messageId: '2' };
  const rows = repliesFor([code, review, code, { ...code, replyTo: null }], 'task');
  const counts = { Code: 1, Review: 1 };
  const workers = { Code: 'c', Review: 'r' };
  verifyRecipients(rows, ['r', 'c'], 'ok', counts, workers);
  expect(() => verifyRecipients([code, code], ['r', 'c'], 'ok', counts, workers)).toThrow();
  expect(() => verifyRecipients([...rows, code], ['r', 'c'], 'ok', counts, workers)).toThrow();
  expect(() => verifyRecipients([code], ['c'], 'ok', counts, workers)).toThrow();
  expect(() => verifyRecipients(rows, ['c', 'r'], 'ok', { ...counts, Review: 0 }, workers)).toThrow();
  expect(() => repliesFor([code, { ...code, from: 'r' }], 'task')).toThrow();
});

it('requires positive current membership evidence and rejects old text in either surface', () => {
  const ids = ['new'];
  const hidden = ['old'];
  assertCurrentMembership(ids, ids, hidden, 'new');
  for (const bad of [[], ['new', 'old']]) {
    expect(() => assertCurrentMembership(bad, ids, hidden, 'new')).toThrow();
    expect(() => assertCurrentMembership(ids, bad, hidden, 'new')).toThrow();
  }
});

it.each([['c', 'r'], ['r', 'c']])('follows the first rendered answer from %s', (first, other) => {
  const workers = { Code: 'c', Review: 'r' };
  const rows = ['c', 'r'].map(from => ({ from, messageId: from + '1', message: 'ok' }));
  const chosen = firstReply(rows, ['task', first + '1', other + '1']);
  expect(chosen.from).toBe(first);
  expect(() => firstReply(rows, [first + '1'])).toThrow();
  const counts = { Code: Number(first === 'c'), Review: Number(first === 'r') };
  verifyRecipients([chosen], [first], 'ok', counts, workers);
  expect(() => verifyRecipients([chosen], [first], 'ok', { Code: 1, Review: 1 }, workers)).toThrow();
});

it('requires the actual accepted group write', () => {
  const delivery = { accepted: true, queued: false, conversationId: 'g', target: 'g', messageId: 'm' };
  const result = { ok: true, conversationId: 'g', messageId: 'm', deliveries: [delivery] };
  acceptedPost(result, 'g');
  for (const change of [{ accepted: false }, { target: 'x' }, { messageId: 'other' }, { queued: true }]) {
    expect(() => acceptedPost({ ...result, deliveries: [{ ...delivery, ...change }] }, 'g')).toThrow();
  }
});

it('requires a complete current read and waits for all pending ranges', () => {
  const params = { conversationId: 'g', mode: 'tail' };
  const result = { ...params, ok: true, recordAvailable: true, pageCompleteness: 'complete',
    entries: [{ conversationId: 'g', messageId: 'new' }], nextCursor: null, nextOlderCursor: null };
  const call = { method: 'conversations.history', params, answer: { ok: true, result } };
  expect(historyReady([call], 'g', 'new')).toBe(true);
  expect(historyReady([call, { ...call, answer: undefined }], 'g', 'new')).toBe(false);
  expect(() => historyReady([{ ...call, answer: { ok: true, result: { ...result, conversationId: 'x' } } }], 'g', 'new')).toThrow();
  for (const patch of [{ recordAvailable: false }, { mode: 'older' },
    { pageCompleteness: 'syncing' }, { nextOlderCursor: 'x' }, { nextCursor: 'x' }, { entries: [] }]) {
    expect(historyReady([{ ...call, answer: { ok: true, result: { ...result, ...patch } } }], 'g', 'new')).toBe(false);
  }
});

it('needs a fresh directory and unread preview for the rejoined group', () => {
  const list = { method: 'conversations.list', params: { kinds: ['group'] }, answer: { ok: true, result: {
    ok: true, nextCursor: null, conversations: [{ conversationId: 'g', kind: 'group' }] } } };
  const unread = { method: 'conversations.unread.list', params: {}, answer: { ok: true, result: {
    items: [{ conversationId: 'g', preview: null }] } } };
  expect(currentPreview([list], 'g')).toBeUndefined();
  expect(currentPreview([unread], 'g')).toBeUndefined();
  expect(currentPreview([list, unread], 'g')).toBeNull();
});

it('requires the new topic id and title on the member side', () => {
  const topic = { groupId: 'g', conversationId: 't', title: 'new' };
  const item = { method: 'conversations.group.list', params: { groupId: 'g' },
    answer: { ok: true, result: { ok: true, groupId: 'g', conversations: [{ groupId: 'g', conversationId: 'g' }, topic] } } };
  expect(hasTopic([item], topic)).toBe(true);
  expect(hasTopic([item], { ...topic, conversationId: 'wrong' })).toBe(false);
});

it('rejects the identical empty result text when search is unavailable', () => {
  expect(verifiedEmptySearch('empty', 'old', 'old')).toBe(true);
  expect(verifiedEmptySearch('unavailable', 'old', 'old')).toBe(false);
  expect(verifiedEmptySearch('empty', 'another', 'old')).toBe(false);
});

it('requires contiguous after ranges and accepts a complete retry of the same range', () => {
  const page = (mode, cursor, headCursor, messageId, pageCompleteness = 'complete', nextCursor = null) => ({
    method: 'conversations.history', params: { conversationId: 'g', mode, cursor },
    answer: { ok: true, result: { conversationId: 'g', mode, ok: true, recordAvailable: true,
      entries: [{ conversationId: 'g', messageId }], pageCompleteness, headCursor, nextCursor, nextOlderCursor: null } },
  });
  const start = page('tail', undefined, 'one', 'first');
  const end = page('after', 'one', 'two', 'new');
  expect(historyReady([start, page('after', 'unrelated', 'two', 'new')], 'g', 'new')).toBe(false);
  expect(historyReady([start, page('after', 'one', 'two', 'new', 'syncing'), end], 'g', 'new')).toBe(true);
  const middle = page('after', 'one', 'three', 'middle', 'complete', 'two');
  const final = page('after', 'two', 'three', 'new');
  const gap = page('after', 'unrelated', 'four', 'new');
  const loop = page('after', 'two', 'three', 'unconfirmed', 'complete', 'one');
  expect(historyReady([start, middle, loop, end], 'g', 'new')).toBe(false);
  expect(historyReady([start, middle, loop, final], 'g', 'new')).toBe(true);
  expect(historyReady([start, middle, structuredClone(middle), final], 'g', 'new')).toBe(true);
  expect(historyReady([start, middle, final, structuredClone(middle)], 'g', 'new')).toBe(true);
  expect(historyReady([start, middle, gap, final], 'g', 'new')).toBe(true);
  expect(historyReady([start, middle, gap, { ...final, answer: { ...final.answer, result: {
    ...final.answer.result, entries: [] } } }], 'g', 'new')).toBe(false);
  expect(historyReady([start, middle], 'g', 'first')).toBe(false);
  expect(historyReady([start, middle, page('after', 'two', 'three', 'new')], 'g', 'new')).toBe(true);
  expect(historyReady([start, middle, page('after', 'three', 'four', 'new')], 'g', 'new')).toBe(false);
});

it('requires both topic ids in the same snapshot and bounds stale rereads', async () => {
  const topic = { groupId: 'g', conversationId: 't', title: 'new' };
  const main = { groupId: 'g', conversationId: 'g', title: 'main' };
  const snapshot = conversations => ({ method: 'conversations.group.list', params: { groupId: 'g' },
    answer: { ok: true, result: { ok: true, groupId: 'g', conversations } } });
  const seen = [snapshot([main]), snapshot([topic])];
  expect(hasTopic(seen, topic)).toBe(false);
  let attempts = 0;
  expect(await readTopics(async () => ++attempts === 2 ? [snapshot([topic, main])] : seen, topic)).toBe(true);
  expect(attempts).toBe(2);
  attempts = 0;
  expect(await readTopics(async () => { attempts++; return seen; }, topic)).toBe(false);
  expect(attempts).toBe(3);
});

it('blocks only missing evidence and preserves the initial result', async () => {
  const request = { cases: { sample: ['action', 'preview', 'history'] } };
  const result = await evaluate(request, { sample: async ({ step, probe }) => {
    await step('action', () => true);
    await probe('preview', () => evidence(() => false, 'preview', 0));
    await probe('history', () => evidence(() => { throw new Error('contradiction'); }, 'history'));
  } });
  expect(result.results.sample).toEqual({ action: 'PASS', preview: 'BLOCKED', history: 'FAIL' });
});

it.each([
  ['visible old row', 'syncing', 'FAIL'],
  ['wrong conversation', 'complete', 'FAIL'],
  ['wrong entry', 'complete', 'FAIL'],
  ['unlinked old row', 'syncing', 'FAIL'],
  ['no evidence', 'syncing', 'BLOCKED'],
  ['complete', 'complete', 'PASS'],
])('classifies the F13.03 history probe with %s', async (scenario, pageCompleteness, expected) => {
  const params = { mode: 'tail', conversationId: 'g' };
  const result = { ...params, conversationId: scenario === 'wrong conversation' ? 'other' : 'g',
    ok: true, recordAvailable: true, pageCompleteness, nextCursor: null, nextOlderCursor: null,
    entries: [{ conversationId: scenario === 'wrong entry' ? 'other' : 'g', messageId: 'new' }] };
  const reads = [{ method: 'conversations.history', params, answer: { ok: true, result } }];
  if (scenario === 'unlinked old row') reads.push({ ...reads[0], params: { ...params, mode: 'after', cursor: 'gap' },
    answer: { ok: true, result: { ...result, mode: 'after', entries: [{ conversationId: 'g', messageId: 'old' }] } } });
  if (scenario === 'wrong conversation') reads.unshift({ ...reads[0], answer: undefined });
  const visible = async () => scenario === 'visible old row' ? ['old', 'new'] : ['new'];
  const report = await evaluate({ cases: { 'F13.03': ['history'] } }, {
    'F13.03': ({ probe }) => probeHistory(probe, visible, () => reads, 'g', ['old'], 'new', 30),
  });
  expect(report.results['F13.03']).toEqual({ history: expected });
});

it.each(['missing', 'empty page', 'empty cursor', 'numeric cursor', 'stalled', 'invalid head'])(
  'rejects an invalid continuation (%s) until the original cursor is read again', kind => {
    const page = (mode, cursor, headCursor, nextCursor, messageId) => ({
      method: 'conversations.history', params: { conversationId: 'g', mode, cursor },
      answer: { ok: true, result: { conversationId: 'g', mode, ok: true, recordAvailable: true,
        entries: [{ conversationId: 'g', messageId }], pageCompleteness: 'complete', headCursor, nextCursor,
        nextOlderCursor: null } },
    });
    const start = page('tail', undefined, 'A', null, 'first');
    const broken = page('after', 'A', 'C', 'C', 'unconfirmed');
    const result = broken.answer.result;
    if (kind === 'missing') delete result.nextCursor;
    if (kind === 'empty page') result.entries = [];
    if (kind === 'empty cursor') result.nextCursor = '';
    if (kind === 'numeric cursor') result.nextCursor = 7;
    if (kind === 'stalled') result.nextCursor = 'A';
    if (kind === 'invalid head') result.headCursor = 7;
    const last = page('after', 'C', 'D', null, 'new');
    const retry = page('after', 'A', 'D', null, 'new');
    expect(historyReady([start, broken, last], 'g', 'new')).toBe(false);
    expect(historyReady([start, broken, last, retry], 'g', 'new')).toBe(true);
    expect(historyReady([start, broken, retry], 'g', 'unconfirmed')).toBe(false);
    result.conversationId = 'wrong';
    expect(() => historyReady([start, broken, retry], 'g', 'new')).toThrow();
  },
);

it('fails the probe for a hidden message even on a page without a continuation field', async () => {
  const reads = [{ method: 'conversations.history', params: { conversationId: 'g', mode: 'after', cursor: 'A' },
    answer: { ok: true, result: { ok: true, conversationId: 'g', mode: 'after', headCursor: 'C',
      entries: [{ conversationId: 'g', messageId: 'old' }] } } }];
  const report = await evaluate({ cases: { 'F13.03': ['history'] } }, {
    'F13.03': ({ probe }) => probeHistory(probe, async () => ['new'], () => reads, 'g', ['old'], 'new', 30),
  });
  expect(report.results['F13.03']).toEqual({ history: 'FAIL' });
});
