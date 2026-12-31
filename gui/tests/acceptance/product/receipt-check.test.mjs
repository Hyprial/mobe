import { expect, it } from 'vitest';
import { evaluate, Unavailable } from './support/runtime.mjs';
import { historyEvidence, restoreReceiver, stopReceiver } from './delivery-interruption.mjs';
import { verifyDevicePair } from './receipt-progress.mjs';
import { verifyClick, requireRecheck, verifiedRow } from './support/recheck.mjs';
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

it.each([
  [{ nextCursor: 'legacy' }, 'legacy'],
  [{ nextCursor: 'legacy', nextOlderCursor: null }, null],
  [{ nextCursor: 'legacy', nextOlderCursor: 'older' }, 'older'],
])('F28.03 旧页游标仅在未提供时回退 %j', async (cursors, next) => {
  const reads = [];
  const history = async (_, cursor) => {
    reads.push(cursor);
    return cursor ? page(original) : { ...page(), ...cursors };
  };
  const result = await messageRecheck({ history }, 'doc')('selected', '原文');
  expect(reads).toEqual(next ? [undefined, next] : [undefined]);
  expect(result).toBe(next ? '已写入原对话' : null);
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

it('F28.03 / F29.01 每次点击只有对应会话的一次读取', () => {
  const read = { method: 'conversations.history', params: { conversationId: 'doc', mode: 'tail' },
    answer: { ok: true, result: { ...page(original), ok: true, conversationId: 'doc' } } };
  const verify = calls => verifyClick(calls, 'doc', 'selected', '原文');
  expect(verify([read]).entry).toEqual(original);
  const extra = { method: 'message.send.key_lookup', params: { operationKey: 'settled' } };
  expect(() => verify([read, extra])).toThrow();
  expect(() => verify([extra, read])).toThrow();
  for (const params of [read.params, { ...read.params, conversationId: 'other' }, { ...read.params, mode: 'older' }]) {
    const extra = { ...read, params };
    expect(() => verify([read, extra])).toThrow();
    expect(() => verify([extra, read])).toThrow();
  }
  expect(() => verify([])).toThrow();
});

it('F28.03 确定的错误及缺少入口为失败，缺环境证据为受阻', async () => {
  const report = await evaluate({ cases: { proof: ['missing', 'wrong', 'offline'] } }, {
    proof: async ({ probe }) => {
      await probe('missing', () => requireRecheck({ isVisible: async () => false }));
      await probe('wrong', () => verifiedRow({ params: { conversationId: 'doc' },
        answer: { ok: true, result: { ...page(), ok: true, conversationId: 'other' } } }, 'doc', 'selected', '原文'));
      await probe('offline', () => verifyClick([{ method: 'conversations.history',
        params: { conversationId: 'doc', mode: 'tail' } }], 'doc', 'selected', '原文'));
    },
  });
  expect(report.results.proof).toEqual({ missing: 'FAIL', wrong: 'FAIL', offline: 'BLOCKED' });
  expect(() => verifyClick([], 'doc', 'selected', '原文')).not.toThrow(Unavailable);
});

it('F28.03 离线及恢复后只核实原条目且没有新增发送', () => {
  const row = { ...original, conversationId: 'direct' };
  const before = { entry: row, status: '已写入原对话，送达未确认', writes: 1 };
  const after = { entry: { ...row, states: [{ state: 'read' }] }, status: '已写入原对话，对方已读', writes: 1 };
  expect(() => verifyDevicePair(before, after)).not.toThrow();
  for (const change of [{ messageId: 'x' }, { message: '别的正文' }, { conversationId: 'other' }, { to: 'other' }]) {
    expect(() => verifyDevicePair(before, { ...after, entry: { ...row, ...change } })).toThrow();
  }
  expect(() => verifyDevicePair(before, { ...after, writes: 2 })).toThrow();
  expect(() => verifyDevicePair(after, after)).toThrow();
});

it('F29.01 读取不到证据与已确定的历史不一致分别报告', async () => {
  const result = await evaluate({ cases: { trial: ['missing', 'wrong'] } }, {
    trial: async ({ probe }) => {
      await probe('missing', () => historyEvidence(async () => null));
      await probe('wrong', () => historyEvidence(async () => ({ invalid: true })));
    },
  });
  expect(result.results.trial).toEqual({ missing: 'BLOCKED', wrong: 'FAIL' });
});

it('F28.03 临时故障不撤权，详情关闭后明确拒绝仍交给控制器判断当前会话', async () => {
  const denied = [];
  const controller = new AbortController();
  const check = code => messageRecheck({ history: async () => { throw { code }; } }, 'doc',
    () => ({ current: () => true, granted() {}, denied(error) { denied.push(error.code); return true; } }))('selected', '原文', true, controller.signal);
  await expect(check('REQUEST_TIMEOUT')).rejects.toMatchObject({ code: 'REQUEST_TIMEOUT' });
  expect(denied).toEqual([]);
  expect(await check('CONVERSATION_NOT_FOUND')).toBeNull();
  const late = check('CONVERSATION_NOT_MEMBER');
  controller.abort();
  expect(await late).toBeNull();
  expect(denied).toEqual(['CONVERSATION_NOT_FOUND', 'CONVERSATION_NOT_MEMBER']);
  expect(await check('CONVERSATION_NOT_FOUND')).toBeNull();
  expect(denied).toHaveLength(2);
});

it('F28.03 缺少停机能力受阻，停机未完成则失败', async () => {
  const result = await evaluate({ cases: { trial: ['missing', 'timeout', 'stopped'] } }, {
    trial: async ({ probe }) => {
      await probe('missing', () => stopReceiver(async () => null));
      await probe('timeout', () => stopReceiver(async () => ({ failed: true })));
      await probe('stopped', () => stopReceiver(async () => true));
    },
  });
  expect(result.results.trial).toEqual({ missing: 'BLOCKED', timeout: 'FAIL', stopped: 'PASS' });
});

it('F28.03 已离线的接收设备恢复失败必须报错', async () => {
  expect(await restoreReceiver(async () => 'ready')).toBe('ready');
  for (const failed of [null, { failed: true }]) {
    await expect(restoreReceiver(async () => failed)).rejects.not.toBeInstanceOf(Unavailable);
  }
  await expect(restoreReceiver(async () => { throw new Unavailable(); })).rejects.not.toBeInstanceOf(Unavailable);
});
