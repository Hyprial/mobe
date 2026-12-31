import assert from 'node:assert/strict';
import { chatPage, recentConversation } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { bubble, button, group, input, submit, token } from './support/chat.mjs';
import { beforeOpen, receivedPage } from './support/conversation-checks.mjs';
import { fixture } from './support/fixture-3178.mjs';
import { attempts, inspect } from './support/recheck.mjs';
import { ask, entries, turnsFor } from './support/replies.mjs';

export function verifyDevicePair(before, after) {
  assert.equal(before.status, '已写入原对话，送达未确认');
  assert.ok(!before.entry.states?.some(peer => ['read', 'delivered'].includes(peer.state)));
  assert.notEqual(before.entry.deliveryReceipt, 'delivered');
  for (const key of ['messageId', 'message', 'conversationId', 'from', 'to']) {
    assert.ok(before.entry[key]);
    assert.equal(after.entry[key], before.entry[key]);
  }
  assert.equal(after.writes, before.writes);
}

export async function deviceReceipt(view, document, id, text, reader, info, receipt) {
  const peer = () => receivedPage({ ...info, bodyA: text }, 'B', reader.calls, receipt);
  await waitFor(peer, 'recipient device history', 45_000);
  assert.equal(peer().entries.filter(row => row.messageId === id).length, 1);
  const detail = await inspect(view, document, id, text, {
    from: 'user:' + info.uidA, to: 'user:' + info.uidB, conversation: receipt.conversationId,
  });
  const { entry, status } = await detail.recheck();
  const state = entry.states?.length === 1 && !entry.states[0].agent ? entry.states[0].state : undefined;
  if (state === 'read') assert.equal(status, '已写入原对话，对方已读');
  else if (state === 'delivered' || (!entry.states && entry.deliveryReceipt === 'delivered')) {
    assert.equal(status, '已写入原对话，已送达对方设备');
  } else {
    assert.match(status, /送达未确认/);
    assert.doesNotMatch(status, /已读|任务完成|已送达/);
  }
  await detail.close();
  return { entry, status, writes: attempts(view).length };
}

export const readAndMention = () => fixture('questions', async ({ info, views: [owner, reader], control }) => {
  const other = await control('parking');
  await recentConversation(reader.page, other).first().click();
  await button(chatPage(reader.page), '打开对象面板').filter({ hasText: '临时对照群' }).waitFor();
  await input(reader.page).waitFor();
  await group(owner, info);
  const text = token();
  const sent = await submit(owner, text, 'conversations.post');
  const id = sent.result.messageId;
  assert.equal(sent.params.conversationId, info.group);
  await waitFor(async () => {
    const row = await control('read-progress');
    return row?.latest === id && row.unread > 0 && row.last !== id;
  }, 'unread at recipient');
  const expected = { from: 'user:' + info.uidA, conversation: info.group };
  const detail = await inspect(owner, info.group, id, text, expected);
  assert.equal((await detail.recheck()).status, '已写入原对话');
  const since = beforeOpen(reader.calls, info.group, id);
  await group(reader, info);
  await bubble(reader.page, id).waitFor();
  assert.equal((await bubble(reader.page, id).innerText()).trim(), text);
  await waitFor(async () => {
    const marks = reader.calls.slice(since).filter(c => c.method === 'conversations.read.mark' &&
      c.params.conversationId === info.group && c.params.throughMessageId === id);
    if (!marks[0]?.answer) return false;
    assert.equal(marks.length, 1);
    assert.equal(marks[0].answer.ok, true);
    assert.equal(marks[0].answer.result.lastReadMessageId, id);
    const row = await control('read-progress');
    return row?.last === id && row.unread === 0;
  }, 'read through original');
  assert.equal((await detail.recheck()).status, '已写入原对话');
  await detail.close();
  assert.deepEqual(await turnsFor(control, info.group, id), []);
  const n = attempts(owner).length;
  const reply = await ask(owner, { ...info, sender: info.uidA }, '按顺序编号，只回答编号和名称：红茶、咖啡',
    '1. 红茶\n2. 咖啡', [], control);
  const question = attempts(owner)[n].answer.result.messageId;
  const original = entries(owner.calls, info.group).find(row => row.messageId === question);
  assert.ok(original && original.mentions.includes(info.agent));
  const task = await inspect(owner, info.group, question, original.message, expected);
  const result = await task.recheck();
  assert.match(result.status, /已收到被提及成员的回复/);
  assert.ok(entries(owner.calls, info.group).some(row => row.messageId === reply &&
    row.replyTo?.messageId === question && row.from === info.agent));
  assert.equal((await turnsFor(control, info.group, question)).length, 1);
  assert.equal(attempts(owner).length, n + 1);
});
