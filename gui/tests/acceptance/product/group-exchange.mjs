import assert from 'node:assert/strict';
import { waitFor } from '../support/home.mjs';
import { bubble, button, group, input, messages, submit, token } from './support/chat.mjs';
import { entries, turnsFor } from './support/replies.mjs';
import { fixture } from './support/fixture-3178.mjs';
import { run } from './support/runtime.mjs';

await run({
  G11: ({ step }) => fixture('questions', async ({ views: [owner, member], info, control }) => {
    await group(owner, info);
    await group(member, info);
    const exchange = async (writer, reader, uid) => {
      const text = token();
      const { params, result } = await submit(writer, text, 'conversations.post');
      assert.equal(params.conversationId, info.group);
      assert.deepEqual(params.mentions ?? [], []);
      assert.equal(result.actingPrincipal, 'user:' + uid);
      const id = result.messageId;
      const row = bubble(reader.page, id);
      await row.waitFor();
      assert.equal((await row.innerText()).trim(), text);
      const match = () => entries(reader.calls, info.group).find(e => e.messageId === id);
      await waitFor(match, 'replicated message');
      assert.equal(match().from, result.actingPrincipal);
      assert.equal(match().message, text);
      return id;
    };
    const a = await step('action', () => exchange(owner, member, info.uidA));
    const b = await step('authors', () => exchange(member, owner, info.uidB));
    await step('outcome', async () => {
      assert.notEqual(a, b);
      for (const id of [a, b]) assert.deepEqual(await turnsFor(control, info.group, id), []);
    });
    await step('recovery', async () => {
      const text = token();
      let committed;
      await member.page.route('**/daemon/request/conversations.post', async route => {
        committed = await (await route.fetch({ maxRetries: 0 })).json();
        await route.abort('connectionreset');
      }, { times: 1 });
      await input(member.page).fill(text);
      await button(member.page, '发送').click();
      await button(member.page, '关闭提示').waitFor();
      assert.equal(committed?.ok, true);
      const id = committed.result.messageId;
      assert.ok(id && id !== a && id !== b);
      await bubble(owner.page, id).waitFor();
      for (const view of [member, owner]) {
        await view.page.reload({ waitUntil: 'domcontentloaded' });
        await group(view, info);
        for (const key of [a, b, id]) await bubble(view.page, key).waitFor();
        assert.equal(await messages(view.page).filter({ hasText: text }).count(), 1);
        const attempts = view.calls.filter(c => c.method === 'conversations.post' && c.params.message === text);
        assert.equal(attempts.length, view === member ? 1 : 0);
      }
    });
  }),
});
