import assert from 'node:assert/strict';
import { acceptedId, historyId } from '../../../scripts/user-dm-acceptance.mjs';
import { chatPage } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { bubble, button, group, input, submit, token } from './support/chat.mjs';
import { fixture } from './support/fixture-3178.mjs';
import { run } from './support/runtime.mjs';

const writes = view => view.calls.filter(c => ['message.send', 'conversations.post'].includes(c.method));
const recent = (page, name) => page.getByRole('navigation', { name: '最近对话' })
  .locator('li[data-conversation-id]').filter({ hasText: name });

async function receive(view, info, side, id) {
  const writer = side === 'A' ? 'B' : 'A';
  const results = method => view.calls.filter(c => c.method === method && c.answer?.ok).map(c => c.answer.result);
  let document;
  await waitFor(() => {
    const heads = results('conversations.list').flatMap(r => r.conversations);
    document = results('conversations.history').find(page =>
      historyId(info, side, writer, heads, [page], id) === id);
    return document;
  }, 'private message from the selected account', 30_000);
  const message = bubble(view.page, id);
  await message.waitFor();
  assert.equal((await message.innerText()).trim(), info['body' + writer]);
  return document;
}

await run({
  'F10.02': ({ step, probe, combine }) => fixture('private', async ({ views: [recipient, sender], info, control }) => {
    info.bodyB = token();
    info.bodyA = token();
    const { page } = sender;
    const picker = page.locator('[data-page="chat-new"]');
    const target = uid => picker.locator('[data-target-id="user:' + uid + '"]');
    const open = async () => {
      await button(page, '新建对话').click();
      await target(info.uidA).waitFor();
    };
    await group(recipient, info);
    await step('cancel', async () => {
      await open();
      await button(picker, '返回对话').click();
      await picker.waitFor({ state: 'hidden' });
      assert.equal(writes(sender).length, 0);
    });
    const first = await step('action', async () => {
      await open();
      const chosen = target(info.uidA);
      await target(info.uidC).waitFor();
      assert.ok((await chosen.innerText()).includes(info.nameA));
      assert.notEqual(await chosen.innerText(), await target(info.uidC).innerText());
      await chosen.getByRole('button').click();
      await input(page).waitFor();
      const { params, result } = await submit(sender, info.bodyB);
      return acceptedId(info, 'B', params, result);
    });
    const history = await step('roundtrip', async () => {
      const row = recent(recipient.page, info.nameB);
      await row.getByRole('button').click({ timeout: 30_000 });
      const incoming = await receive(recipient, info, 'A', first);
      const { params, result } = await submit(recipient, info.bodyA);
      const reply = acceptedId(info, 'A', params, result);
      assert.notEqual(first, reply);
      const back = await receive(sender, info, 'B', reply);
      assert.equal(back.legacyConversationId, incoming.legacyConversationId);
      assert.equal(writes(sender).length, 1);
      assert.equal(writes(recipient).length, 1);
      return back;
    });
    await probe('isolation', async () => {
      assert.equal(await control('denied:' + history.conversationId), true);
    });
    combine('recovery', 'cancel', 'isolation');
    await step('outcome', async () => {
      const heading = chatPage(page).getByRole('heading').filter({ hasText: info.nameA });
      const account = info.uidA.slice(-4);
      assert.ok((await heading.innerText()).includes(account));
      assert.ok((await recent(page, info.nameA).innerText()).includes(account));
    });
  }),
});
