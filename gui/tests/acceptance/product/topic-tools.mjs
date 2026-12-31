import assert from 'node:assert/strict';
import { chatPage } from '../support/browser.mjs';
import { bubble, button, group, input, submit, token } from './support/chat.mjs';
import { receipt } from './support/runtime.mjs';

export const tab = (page, name) => chatPage(page).getByRole('tab', { name });
export const selected = page => chatPage(page).getByRole('tab', { selected: true });
export async function prepare(owner, title) {
  await button(chatPage(owner.page), '在 每周同步 新建对话').click();
  const dialog = owner.page.getByRole('dialog', { name: '新建群内对话' });
  await dialog.getByRole('textbox', { name: '对话标题' }).fill(title);
  return dialog;
}

export async function topics({ views: [owner, member], info }) {
  await group(owner, info);
  await group(member, info);
  const first = (await selected(member.page).innerText()).trim();
  const title = token();
  const since = owner.calls.length;
  const dialog = await prepare(owner, title);
  await button(dialog, '创建对话').click();
  const { result } = await receipt(owner.calls, 'conversations.group.create', since);
  assert.equal(result.groupId, info.group);
  assert.ok(result.conversationId && result.conversationId !== info.group);
  await group(member, info);
  await tab(member.page, title).waitFor();
  const choose = async (view, second) => {
    const label = second ? title : first;
    await tab(view.page, label).click();
    await chatPage(view.page).getByRole('tab', { name: label, selected: true }).waitFor();
    await input(view.page).waitFor();
  };
  const post = async (view, second, text) => {
    const { params, result: sent } = await submit(view, text, 'conversations.post');
    assert.equal(params.conversationId, second ? result.conversationId : info.group);
    await bubble(view.page, sent.messageId).waitFor();
    return sent.messageId;
  };
  return { owner, member, choose, post, title, first };
}
