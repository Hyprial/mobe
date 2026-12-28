import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { chatPage, recentConversation } from '../../support/browser.mjs';
import { waitFor } from '../../support/home.mjs';
import { receipt } from './runtime.mjs';

export const button = (root, name) => root.getByRole('button', { name, exact: true });
export const input = page => chatPage(page).getByRole('textbox', { name: '发消息', exact: true });
export const messages = page => chatPage(page).locator('li[data-message-id]');
export const token = () => '探针-' + randomBytes(6).toString('hex');
export const bubble = (page, id) => chatPage(page).locator('li[data-message-id=' + JSON.stringify(id) + '] .chat-message__bubble');
export const entries = (calls, id) => calls.filter(c => c.method === 'conversations.history' &&
  c.answer?.ok && c.params.conversationId === id).flatMap(c => c.answer.result.entries);
export const ids = page => messages(page).evaluateAll(rows => rows.map(row => row.dataset.messageId));

export async function group(view, info) {
  await recentConversation(view.page, info.group).first().click();
  await button(chatPage(view.page), '打开对象面板').filter({ hasText: '每周同步' }).waitFor();
  await input(view.page).waitFor();
}

export async function submit(view, text, method = 'message.send', mention = false) {
  const { page, calls } = view;
  const box = input(page);
  if (mention) {
    await box.pressSequentially('@');
    await page.getByRole('option', { name: '提及 Code，Agent', exact: true }).click();
    await box.pressSequentially(text);
  } else {
    await box.fill(text);
  }
  const since = calls.length;
  await button(chatPage(page), '发送').click();
  const call = await receipt(calls, method, since);
  assert.ok(call.params.message.includes(text));
  assert.ok(call.result.messageId);
  await bubble(page, call.result.messageId).waitFor();
  return call;
}

export function verifyReply(row, agent, sent, previous, expected) {
  assert.ok(row.messageId && row.messageId !== sent && !previous.includes(row.messageId));
  assert.equal(row.from, agent);
  assert.equal(row.replyTo?.messageId, sent);
  assert.equal(row.message.trim(), expected);
}

export async function ask(view, info, text, expected, previous = []) {
  const { page, calls } = view;
  const before = [...previous, ...await ids(page)];
  const since = calls.length;
  const { params, result } = await submit(view, text, 'conversations.post', true);
  assert.equal(params.conversationId, info.group);
  assert.deepEqual(params.mentions, [info.agent]);
  assert.equal(result.actingPrincipal, 'user:' + info.sender);
  let reply;
  await waitFor(() => {
    reply = entries(calls.slice(since), info.group).find(row =>
      row.from === info.agent && row.replyTo?.messageId === result.messageId);
    return reply;
  }, 'linked answer', 60_000);
  verifyReply(reply, info.agent, result.messageId, before, expected);
  const visible = bubble(page, reply.messageId);
  await visible.waitFor();
  assert.equal((await visible.innerText()).trim(), expected);
  return reply.messageId;
}
