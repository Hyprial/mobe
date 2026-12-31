import { expect, it } from 'vitest';
import { verifiedRow } from './support/recheck.mjs';
import { messageRecheck } from '../../../src/features/chat/impl/message/recheck-message';

const original = { kind: 'message', messageId: 'selected', message: '原文', from: 'self', to: 'person' };
const page = (...entries) => ({ entries, recordAvailable: true, pageCompleteness: 'complete' });
const check = p => messageRecheck({ history: async () => p }, 'doc')('selected', '原文', true);

it('F28.03 区分写入、设备确认和已读，不借用相邻消息凭据', async () => {
  const other = { ...original, messageId: 'other', deliveryReceipt: 'delivered' };
  expect(await check(page(other, original))).toBe('已写入原对话，送达未确认');
  expect(await check(page({ ...original, deliveryReceipt: 'delivered' }))).toBe('已写入原对话，已送达对方设备');
  expect(await check(page({ ...original, deliveryReceipt: 'expired' }))).toContain('已过期');
  expect(await check(page({ ...original, deliveryReceipt: 'delivered', editedAtMs: 5 }))).toContain('送达未确认');
  expect(await check(page(other))).toBeNull();
  expect(await check(page(original, original))).toBeNull();
  expect(await check(page({ ...original, message: '不同' }))).toBeNull();
  expect(await check(page({ ...original, bodyOmitted: 'redacted' }))).toBeNull();
  expect(await check({ ...page(original), pageCompleteness: 'syncing' })).not.toContain('已写入');
});

it('F28.03 只核对原对话中的提及与关联回复，分页不重发', async () => {
  const reads = [];
  const reply = { ...original, from: 'code', replyTo: { messageId: 'selected' }, messageId: 'answer' };
  const question = { ...original, mentions: ['code'] };
  const api = { history: async (...args) => {
    reads.push(args);
    return args[1] ? page(question) : { ...page(reply), nextOlderCursor: 'older' };
  } };
  expect(await messageRecheck(api, 'doc')('selected', '原文')).toBe('已写入原对话，已收到被提及成员的回复');
  expect(reads).toEqual([['doc', undefined, 'tail'], ['doc', 'older', 'older']]);
  expect(await messageRecheck({ history: async () => page(question) }, 'doc')('selected', '原文'))
    .toBe('已写入原对话，已查记录中没有被提及成员的回复');
  for (const change of [{ from: 'other' }, { replyTo: { messageId: 'other' } }, { bodyOmitted: 'private' }]) {
    expect(await check(page(question, { ...reply, ...change }))).toContain('已查记录中没有被提及成员的回复');
  }
});

it('F28.03 拒绝错会话、缺失和重复的回执证据', () => {
  const proof = { params: { conversationId: 'doc' }, answer: { ok: true, result: {
    ...page(original), ok: true, conversationId: 'doc',
  } } };
  const read = () => verifiedRow(proof, 'doc', 'selected', '原文');
  expect(read()).toEqual(original);
  for (const change of [{ conversationId: 'other' }, { entries: [] }, { entries: [original, original] },
    { recordAvailable: false }, { pageCompleteness: 'syncing' }]) {
    proof.answer.result = { ...page(original), ok: true, conversationId: 'doc', ...change };
    expect(read).toThrow();
  }
});

it('F28.03 共写对话只认原条目的对端状态，区分设备与已读', async () => {
  const progress = (...states) => check(page({ ...original, states }));
  expect(await progress({ state: 'delivered' })).toBe('已写入原对话，已送达对方设备');
  expect(await progress({ state: 'read' })).toBe('已写入原对话，对方已读');
  for (const states of [[{ state: 'waiting' }], [{ state: 'read', agent: 'code' }],
    [{ state: 'read' }, { state: 'delivered' }], [{ state: 'saved' }]]) {
    expect(await progress(...states)).toBe('已写入原对话，送达未确认');
  }
});
