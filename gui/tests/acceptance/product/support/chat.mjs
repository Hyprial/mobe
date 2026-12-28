import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { chatPage, recentConversation } from '../../support/browser.mjs';
import { receipt } from './runtime.mjs';

export const button = (root, name) => root.getByRole('button', { name, exact: true });
export const input = page => chatPage(page).getByRole('textbox', { name: '发消息', exact: true });
export const messages = page => chatPage(page).locator('li[data-message-id]');
export const token = () => '探针-' + randomBytes(6).toString('hex');
export const bubble = (page, id) => chatPage(page).locator('li[data-message-id=' + JSON.stringify(id) + '] .chat-message__bubble');
export const ids = page => messages(page).evaluateAll(rows => rows.map(row => row.dataset.messageId));

export async function group(view, info) {
  await recentConversation(view.page, info.group).first().click();
  await button(chatPage(view.page), '打开对象面板').filter({ hasText: '每周同步' }).waitFor();
  await input(view.page).waitFor();
}

export async function submit(view, text, method = 'message.send', compose) {
  const { page, calls } = view;
  const box = input(page);
  if (compose) await compose(box);
  else await box.fill(text);
  const since = calls.length;
  await button(chatPage(page), '发送').click();
  const call = await receipt(calls, method, since);
  assert.ok(call.params.message.includes(text));
  assert.ok(call.result.messageId);
  await bubble(page, call.result.messageId).waitFor();
  return call;
}
