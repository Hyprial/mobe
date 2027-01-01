import assert from 'node:assert/strict';
import { test } from 'vitest';
import { awaitMountedReply, landed, linkedQuestion, olderQuestions, pagePadding, quotedExchange, sameExchange } from './dialogue-evidence.mjs';

const actors = { thread: 'dm', inbox: 'user:me', target: 'a.worker' };
const question = { messageId: 'q', conversationId: 'dm', from: 'user:me', to: 'a.worker', message: '篇幅' };
const answer = { messageId: 'r', conversationId: 'dm', from: 'a.worker', to: 'user:me', intent: 'reply', message: '三页' };
const exchange = { mid: 'q', question: '篇幅', answer: '三页', reply: { id: 'r', original: 'q', ack: true } };
const observed = (items, expected = exchange) => sameExchange(actors, items, expected);

test('correlates the actual request and reply even when another pair finishes first', () => {
  const items = [question, { ...question, messageId: 'q2', message: '分工' },
    { ...answer, messageId: 'r2', message: '协同' }, answer];
  assert.equal(observed(items), true);
});

for (const [name, mismatch] of Object.entries({
  'missing answer': [question],
  'duplicate request': [question, { ...question, messageId: 'another' }, answer],
  'second answer': [question, answer, { ...answer, messageId: 'duplicate' }],
  'reused identity': [question, { ...question, message: 'new' }, answer],
  'another sender': [question, { ...answer, from: 'a.other' }],
  'wrong recipient': [question, { ...answer, to: 'user:other' }],
  'wrong target': [{ ...question, to: 'a.other' }, answer],
  'different thread': [question, { ...answer, conversationId: 'other' }],
  'unsolicited request': [question, { ...answer, intent: 'request' }],
  'wrong text': [question, { ...answer, message: 'other' }],
  'answer first': [answer, question],
})) {
  test('cannot confirm an exchange: ' + name, () => assert.equal(observed(mismatch), false));
}

test('a mismatched or unacknowledged reply does not settle a question', () => {
  for (const delta of [{ ack: false }, { original: 'q2' }, { id: 'q' }, { id: '' }]) {
    assert.equal(observed([question, answer], { ...exchange, reply: { ...exchange.reply, ...delta } }), false);
  }
});

test('visually matching text cannot substitute a different or hidden question', () => {
  const quoted = { visible: true, messageId: 'q', excerpt: '篇幅' };
  assert.equal(linkedQuestion([quoted], exchange), true);
  for (const bad of [[], [quoted, quoted], [{ ...quoted, messageId: 'q2' }],
    [{ ...quoted, excerpt: '分工' }], [{ ...quoted, visible: false }]]) {
    assert.equal(linkedQuestion(bad, exchange), false);
  }
});

const common = '报告📋'.repeat(40);
const prompts = ['篇幅是多少？', '分工怎样安排？'].map((subject, i) => ({
  mid: 'q' + i, question: common + subject, answer: '答复' + i,
  reply: { original: 'q' + i, id: 'r' + i, ack: true },
}));
const sent = prompts.map(p => ({ ...question, messageId: p.mid, message: p.question }));
const answers = prompts.map(p => ({
  ...answer, messageId: p.reply.id, message: p.answer, replyTo: { messageId: p.mid, from: actors.inbox, excerpt: common },
})).reverse();
const history = [...sent, ...answers];
const picked = { id: 'q0', text: prompts[0].question, visible: true };

test('bind two identical 120-character excerpts to distinct older questions in reverse reply order', () => {
  assert.ok(olderQuestions(answers, sent, prompts));
  for (const item of prompts) {
    assert.ok(quotedExchange(actors, history, item));
    const source = { visible: true, messageId: item.mid, excerpt: common };
    assert.ok(linkedQuestion([source], item));
    assert.equal(linkedQuestion([{ ...source, excerpt: common.slice(0, 120) }], item), false);
    assert.equal(linkedQuestion([{ ...source, excerpt: item.question }], item), false);
  }
});

for (const [name, link] of Object.entries({
  absent: undefined, wrong: { messageId: 'q1' }, author: { from: actors.target },
  clipped: { excerpt: common.slice(0, 120) }, swapped: { excerpt: '分工怎样安排？' },
})) {
  test('reject a reply with a mismatched original in history: ' + name, () => {
    const replyTo = link && { ...answers[1].replyTo, ...link };
    assert.equal(quotedExchange(actors, [...sent, answers[0], { ...answers[1], replyTo }], prompts[0]), false);
  });
}

for (const [name, tail, page] of [
  ['question in tail', [...sent, ...answers], []],
  ['duplicate', answers, [...sent, sent[0]]],
  ['missing source', answers, [sent[0]]],
  ['response only on older page', [answers[0]], [...sent, answers[1]]],
  ['double response', [...answers, answers[0]], sent],
  ['wrong order', [...answers].reverse(), sent],
  ['overlap', [...answers, sent[0]], sent],
  ['wrong order of questions', answers, [...sent].reverse()],
  ['missing tail', null, sent],
  ['missing older page', answers, undefined],
]) {
  test('do not infer an older-page lookup: ' + name, () => {
    assert.equal(olderQuestions(tail, page, prompts), false);
  });
}

test('highlight the original full question in view, not a matching prefix or another row', () => {
  assert.equal(landed([picked], prompts[0]), true);
  for (const rows of [[], [picked, picked], [{ ...picked, visible: false }], [{ ...picked, id: 'q1' }],
    [{ ...picked, text: common }], [{ ...picked, text: prompts[1].question }]]) {
    assert.equal(landed(rows, prompts[0]), false);
  }
});

const records = Array.from({ length: 50 }, (_, i) => ({
  ...question, messageId: 'm' + (100 + i), message: '记录 ' + i, createdAtMs: 10 + Math.floor(i / 2),
}));
const expected = new Map(records.map(row => [row.messageId, row.message]));

test('history breaks same-millisecond ties by message ID, independently of local insertion order', () => {
  const entries = [...expected];
  [entries[2], entries[3]] = [entries[3], entries[2]];
  assert.ok(pagePadding(actors, [question, ...records, answer], new Map(entries)));
});

for (const [reason, rows] of [
  ['missing', records.slice(1)],
  ['duplicate', [records[1], ...records.slice(1)]],
  ['same time wrong order', [records[1], records[0], ...records.slice(2)]],
  ['earlier time', [records[0], { ...records[1], createdAtMs: 9 }, ...records.slice(2)]],
  ...Object.entries({ message: 'wrong', from: 'other', to: 'other', conversationId: 'other', createdAtMs: null })
    .map(([key, value]) => [key, [{ ...records[0], [key]: value }, ...records.slice(1)]]),
]) {
  test('reject corrupt history padding ' + reason, () => assert.equal(pagePadding(actors, rows, expected), false));
}

test('refuse to claim pagination with fewer than one full page of fillers', () => {
  assert.equal(pagePadding(actors, records.slice(1), new Map([...expected].slice(1))), false);
});

test('malformed records are negative evidence and cannot interrupt classification', () => {
  assert.equal(sameExchange(actors, [null, question, answer], exchange), false);
  assert.equal(quotedExchange(actors, [...sent, ...answers, null], prompts[0]), false);
  assert.equal(olderQuestions([null, ...answers], sent, prompts), false);
  assert.equal(olderQuestions(answers, [...sent, null], prompts), false);
  assert.equal(pagePadding(actors, [...records, null], expected), false);
});

const source = { messageId: exchange.mid, excerpt: exchange.question, visible: true };
const rendered = { id: exchange.reply.id, text: exchange.answer, visible: true, sources: [source] };
const ready = { selected: ['active'], answers: [rendered] };

async function mountSequence(frames) {
  let probes = 0;
  await awaitMountedReply(() => frames[Math.min(probes++, frames.length - 1)], 'active', exchange,
    async (matches, label, limit) => {
      assert.ok(Number.isFinite(limit) && limit > 0 && limit <= 30000);
      for (let attempt = 0; attempt < 5; attempt++) if (await matches()) return;
      throw new Error('timed out waiting for ' + label);
    });
  return probes;
}

test('a reply can render before its quote, summary and selected conversation', async () => {
  assert.equal(await mountSequence([ready]), 1);
  assert.equal(await mountSequence([
    { ...ready, answers: [] },
    { ...ready, answers: [{ ...rendered, sources: [] }] },
    { ...ready, answers: [{ ...rendered, sources: [{ ...source, visible: false }] }] },
    { ...ready, selected: ['previous'] }, ready,
  ]), 5);
});

for (const [why, frame] of Object.entries({
  selection: { ...ready, selected: [] }, another: { ...ready, selected: ['other'] },
  duplicateSelection: { ...ready, selected: ['active', 'active'] },
  duplicateAnswer: { ...ready, answers: [rendered, rendered] },
  ...Object.fromEntries(Object.entries({
    absent: { sources: [] }, hidden: { visible: false }, wrongReply: { id: 'other' },
    incomplete: { text: '' }, duplicate: { sources: [source, source] },
    hiddenQuote: { sources: [{ ...source, visible: false }] },
    wrongQuote: { sources: [{ ...source, messageId: 'another' }] },
    wrongExcerpt: { sources: [{ ...source, excerpt: '其他问题' }] },
  }).map(([key, change]) => [key, { ...ready, answers: [{ ...rendered, ...change }] }])),
})) {
  test('wait for a matching answer and reject persistent ' + why, async () => {
    await assert.rejects(() => mountSequence([frame]), /timed out waiting for/u);
  });
}
