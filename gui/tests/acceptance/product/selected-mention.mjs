import assert from 'node:assert/strict';
import { recentConversation } from '../support/browser.mjs';
import { group, input, submit } from './support/chat.mjs';
import { ask, entries, turnsFor, verifyPlainText } from './support/replies.mjs';
import { fixture } from './support/fixture-3178.mjs';
import { run } from './support/runtime.mjs';

await run({
  'F12.04': ({ step }) => fixture('questions', async ({ views: [, member], info, control }) => {
    await group(member, info);
    const { page, calls } = member;
    const text = '按顺序编号：买菜、还书';
    const literal = await step('action', async () => {
      const { params, result } = await submit(member, '@Code ' + text, 'conversations.post');
      assert.deepEqual(params.mentions ?? [], []);
      return result.messageId;
    });
    await step('outcome', () => ask(member, { ...info, sender: info.uidB }, text,
      '1. 买菜\n2. 还书', [], control));
    await step('literal', async () => verifyPlainText(literal, await turnsFor(control, info.group, literal),
      entries(calls, info.group)));
    await step('recovery', async () => {
      const box = input(page);
      await box.pressSequentially('@');
      await page.getByRole('option', { name: '提及 Code，Agent', exact: true }).click();
      await box.pressSequentially(text);
      const since = calls.length;
      await control('remove');
      await recentConversation(page, info.group).first().waitFor({ state: 'detached', timeout: 45_000 });
      await page.keyboard.press('Enter');
      assert.ok(!calls.slice(since).some(c => c.method === 'conversations.post'));
      await control('add');
      await group(member, info);
      assert.ok(!(await box.inputValue()).includes('@Code'));
      assert.ok(!calls.slice(since).some(c => c.method === 'conversations.post'));
    });
  }),
});
