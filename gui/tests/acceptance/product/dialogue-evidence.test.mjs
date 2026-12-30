import assert from 'node:assert/strict';
import { test } from 'vitest';
import { linkedQuestion, sameExchange } from './dialogue-evidence.mjs';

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
