import assert from 'node:assert/strict';
import { chatPage, openContacts, recentConversation } from '../support/browser.mjs';
import { button, group, input, token } from './support/chat.mjs';
import { fixture } from './support/fixture-3178.mjs';
import { waitFor } from '../support/home.mjs';
import { hasTopic } from './support/recipient-evidence.mjs';
import { receipt, run, Unavailable } from './support/runtime.mjs';

async function select(page, name) {
  await chatPage(page).getByRole('tab', { name }).click();
  await chatPage(page).getByRole('tab', { name, selected: true }).waitFor();
  await input(page).waitFor();
}

await run({
  'F12.01': ({ step, probe }) => fixture('questions', async ({ views: [owner, member], info, control }) => {
    const { page, calls } = member;
    await group(owner, info);
    await group(member, info);
    const title = token();
    const primary = token();
    const secondary = token();
    const since = calls.length;
    const recent = recentConversation(page, info.group).first();
    const current = () => chatPage(page).getByRole('tab', { selected: true });
    const tabName = async () => (await current().innerText()).trim();
    const first = await tabName();
    assert.ok(first);
    await step('action', async () => {
      await button(chatPage(owner.page), '在 每周同步 新建对话').click();
      const dialog = owner.page.getByRole('dialog', { name: '新建群内对话' });
      await dialog.getByRole('textbox', { name: '对话标题' }).fill(title);
      await button(dialog, '创建对话').click();
      const { result } = await receipt(owner.calls, 'conversations.group.create');
      assert.equal(result.groupId, info.group);
      assert.ok(result.conversationId && result.conversationId !== info.group);
      await openContacts(page);
      const start = calls.length;
      await group(member, info);
      await waitFor(() => hasTopic(calls.slice(start), { groupId: info.group,
        conversationId: result.conversationId, title }), 'member topic directory');
      const other = chatPage(page).getByRole('tab', { name: title });
      await other.waitFor({ timeout: 30_000 });
      const next = (await other.innerText()).trim();
      await select(page, first);
      await input(page).fill(primary);
      await select(page, next);
      assert.equal(await input(page).inputValue(), '');
      await input(page).fill(secondary);
    });
    await step('outcome', async () => {
      const next = await tabName();
      await select(page, first);
      assert.equal(await input(page).inputValue(), primary);
      await select(page, next);
      assert.equal(await input(page).inputValue(), secondary);
    });
    await step('isolation', async () => {
      await group(owner, info);
      for (const name of [first, await tabName()]) {
        await select(owner.page, name);
        assert.equal(await input(owner.page).inputValue(), '');
      }
      assert.equal(await input(page).inputValue(), secondary);
    });
    await probe('account-switch', async () => {
      const second = await tabName();
      const change = async (name, uid) => {
        await page.getByRole('button', { name: '我的账号' }).click();
        const menu = page.getByRole('menuitem', { name: '切换账号', exact: true });
        if (!await menu.isVisible() || !await menu.isEnabled()) {
          await page.keyboard.press('Escape');
          throw new Unavailable();
        }
        await menu.click();
        const start = calls.length;
        await page.getByRole('option', { name, exact: true }).click();
        await waitFor(() => calls.slice(start).some(c => c.method === 'conversations.list' &&
          c.answer?.ok && c.answer.result.ok && c.answer.result.participant === 'user:' + uid), 'active account');
        await group(member, info);
      };
      await change(info.nameA, info.uidA);
      for (const name of [first, second]) {
        await select(page, name);
        assert.equal(await input(page).inputValue(), '');
      }
      await change(info.nameB, info.uidB);
      await select(page, first);
      assert.equal(await input(page).inputValue(), primary);
      await select(page, second);
      assert.equal(await input(page).inputValue(), secondary);
    });
    await step('recovery', async () => {
      await control('remove');
      await recent.waitFor({ state: 'detached', timeout: 45_000 });
      await control('add');
      await recent.waitFor({ timeout: 45_000 });
      await group(member, info);
      await select(page, first);
      assert.equal(await input(page).inputValue(), '');
      const other = chatPage(page).getByRole('tab', { name: title });
      await other.waitFor({ timeout: 30_000 });
      await select(page, (await other.innerText()).trim());
      assert.equal(await input(page).inputValue(), '');
    });
    await step('no-send', () => {
      assert.equal(calls.slice(since).filter(c => ['conversations.post', 'message.send'].includes(c.method)).length, 0);
    });
  }),
});
