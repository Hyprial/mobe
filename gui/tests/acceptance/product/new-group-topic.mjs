import assert from 'node:assert/strict';
import { group, button, token } from './support/chat.mjs';
import { fixture } from './support/fixture-3178.mjs';
import { run } from './support/runtime.mjs';
import { prepare, tab, topics } from './topic-tools.mjs';

await run({
  'F14.01': ({ step }) => fixture('questions', async data => {
    const [owner, member] = data.views;
    const { page, calls } = owner;
    await group(owner, data.info);
    const writes = () => calls.filter(c => c.method === 'conversations.group.create');
    const cancelled = token();
    await step('cancel', async () => {
      await button(await prepare(owner, cancelled), '取消').click();
      assert.equal(writes().length, 0);
      assert.equal(await tab(page, cancelled).count(), 0);
    });
    const { title } = await step('action', () => topics(data));
    await step('outcome', async () => {
      assert.equal(writes().length, 1);
      assert.equal(await tab(member.page, title).count(), 1);
      assert.equal(calls.filter(c => c.method === 'conversations.members.add').length, 0);
    });
    await step('recovery', async () => {
      const next = token();
      const dialog = await prepare(owner, title);
      await button(dialog, '创建对话').click();
      await dialog.getByRole('alert').waitFor();
      await dialog.getByRole('textbox').fill(next);
      let created;
      await page.route('**/daemon/request/conversations.group.create', async route => {
        created = await (await route.fetch({ maxRetries: 0 })).json();
        await route.abort();
      }, { times: 1 });
      await button(dialog, '创建对话').click();
      await tab(member.page, next).waitFor({ timeout: 30_000 });
      assert.ok(created?.ok && created.result.groupId === data.info.group);
      await page.reload({ waitUntil: 'domcontentloaded' });
      await group(owner, data.info);
      assert.equal(await tab(page, title).count(), 1);
      assert.equal(await tab(page, next).count(), 1);
      assert.equal(writes().filter(c => c.params.title === next).length, 1);
    });
  }),
});
