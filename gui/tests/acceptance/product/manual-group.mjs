import assert from 'node:assert/strict';
import { chatPage, openFromPlus, recentConversation } from '../support/browser.mjs';
import { field, fixture, writes } from './support/agent-coverage.mjs';
import { question, state } from './support/agents.mjs';
import { button } from './support/chat.mjs';
import { receipt, run } from './support/runtime.mjs';

await run({
  'F15.03': ({ step }) => fixture('manual', async ({ info, views: [view], control }) => {
    const { page, calls } = view;
    const title = '项目讨论';
    const form = page.locator('[data-page="group-new"]');
    const name = field(form, '群聊名称');
    const open = async () => {
      await openFromPlus(page, '新建群聊', 'group-new');
      assert.equal(await name.inputValue(), '');
      await name.fill(title);
      const search = form.getByRole('searchbox');
      await search.fill(info.nameB);
      const person = form.locator('[data-candidate-id]').filter({ hasText: info.nameB });
      await person.getByRole('checkbox').or(person.getByRole('switch')).click();
      await form.getByLabel('已选成员').getByText('已选 1 位', { exact: true }).waitFor();
      assert.equal(await name.inputValue(), title);
      assert.equal(writes(view, 'conversations.create').length, 0);
    };
    await step('action', async () => {
      const main = await state(control, info.main);
      await question(view, main, '请帮我建群，邀请' + info.nameB, '无法代办建群，请手动创建群聊');
      assert.equal(writes(view, 'conversations.create').length, 0);
      await open();
    });
    await step('cancel', async () => {
      await button(form, '取消').click();
      await form.waitFor({ state: 'hidden' });
      assert.equal(writes(view, 'conversations.create').length, 0);
      assert.equal(await page.getByText(title, { exact: true }).count(), 0);
    });
    const group = await step('recovery', async () => {
      await open();
      await button(form, '创建群聊').click();
      const { params, result } = await receipt(calls, 'conversations.create');
      assert.equal(params.title, title);
      assert.equal(params.members.length, 1);
      assert.ok([info.uidB, info.nameB].some(id => params.members[0].endsWith('user:' + id)));
      assert.ok(result.conversationId);
      return result.conversationId;
    });
    await step('outcome', async () => {
      await recentConversation(page, group).first().waitFor();
      await button(chatPage(page), '打开对象面板').filter({ hasText: title }).click();
      const roster = page.getByRole('list', { name: '群聊成员', exact: true });
      await roster.getByText(info.nameB, { exact: true }).waitFor();
      assert.equal(writes(view, 'conversations.create').length, 1);
    });
  }),
});
