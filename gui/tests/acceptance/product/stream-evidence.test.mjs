import { expect, it } from 'vitest';
import { readTwice } from './stream-recheck.mjs';
import { Unavailable } from './support/runtime.mjs';
import * as evidence from './delivery-proof.mjs';

const original = { document: 'c.doc', conversation: 'dc.target', id: 'm', text: '原文', from: 'user:a' };
const row = { messageId: 'm', message: '原文', from: 'user:a', kind: 'message', conversationId: 'dc.target' };
const answer = () => ({ ok: true, result: {
  ok: true, conversationId: 'c.doc', legacyConversationId: 'dc.target', recordAvailable: true,
  pageCompleteness: 'complete', entries: [row], nextCursor: null, nextOlderCursor: null,
} });

it('F29.01 连续两次查询必须各自读到同一条已恢复消息', () => {
  const proof = evidence.proveRechecks;
  expect(proof).toBeTypeOf('function');
  expect(() => proof(original, [answer(), answer()])).not.toThrow();
  expect(() => proof(original, [answer()])).toThrow();
  for (const change of [
    { conversationId: 'other' }, { legacyConversationId: 'other' }, { entries: [] },
    { entries: [row, row] }, { entries: [{ ...row, message: '别的消息' }] },
    { entries: [{ ...row, messageId: 'other' }] }, { entries: [{ ...row, from: 'user:b' }] },
    { pageCompleteness: 'syncing' }, { recordAvailable: false }, { nextOlderCursor: 'partial' },
  ]) {
    const bad = answer();
    Object.assign(bad.result, change);
    expect(() => proof(original, [bad, answer()])).toThrow();
    expect(() => proof(original, [answer(), bad])).toThrow();
  }
});

it('F29.01 原任务和关联答复都只出现一次，不能拿别的任务补数', () => {
  const verify = evidence.proveTask;
  expect(verify).toBeTypeOf('function');
  const task = { id: 'm' };
  const reply = { ...row, messageId: 'r', from: 'code', replyTo: { messageId: 'm' } };
  const check = (turns, rows) => verify({ id: 'm', agent: 'code', reply: 'r' }, turns, rows);
  expect(() => check([task], [row, reply])).not.toThrow();
  for (const turns of [[], [task, task], [{ id: 'other' }]]) expect(() => check(turns, [row, reply])).toThrow();
  for (const invalid of [[row], [reply, reply], [{ ...reply, from: 'x' }],
    [{ ...reply, messageId: 'y' }], [{ ...reply, replyTo: { messageId: 'other' } }]]) {
    expect(() => check([task], invalid)).toThrow();
  }
});

it.each([{ from: 'user:other' }, { conversationId: 'different' }])(
  'F29.01 首次核实不符立即失败，不让后一次缺证覆盖 %o', async change => {
    let count = 0;
    const wrong = answer();
    wrong.result.entries = [{ ...row, ...change }];
    const read = async () => {
      if (++count > 1) throw new Unavailable();
      return { answer: wrong, verify: () => {} };
    };
    await expect(readTwice(original, read, async () => {})).rejects.toMatchObject({ code: 'ERR_ASSERTION' });
    expect(count).toBe(1);
  },
);
