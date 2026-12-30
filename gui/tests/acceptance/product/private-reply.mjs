import assert from 'node:assert/strict';
import { acceptedId } from '../../../scripts/user-dm-acceptance.mjs';
import { chatPage } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { bubble, button, group, input, submit, token } from './support/chat.mjs';
import { fixture } from './support/fixture-3178.mjs';
import { receivedPage } from './support/conversation-checks.mjs';
import { run } from './support/runtime.mjs';

const writes = view => view.calls.filter(c => ['message.send', 'conversations.post'].includes(c.method));
const recent = (page, name) => page.getByRole('navigation', { name: '最近对话' })
  .locator('li[data-conversation-id]').filter({ hasText: name });

async function receive(view, info, side, receipt) {
  const writer = side === 'A' ? 'B' : 'A';
  let document;
  await waitFor(() => {
    document = receivedPage(info, side, view.calls, receipt);
    return document;
  }, 'private message from the selected account', 30_000);
  const message = bubble(view.page, receipt.messageId);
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
      acceptedId(info, 'B', params, result);
      return result;
    });
    const history = await step('roundtrip', async () => {
      const row = recent(recipient.page, info.nameB);
      await row.getByRole('button').click({ timeout: 30_000 });
      const incoming = await receive(recipient, info, 'A', first);
      const { params, result } = await submit(recipient, info.bodyA);
      acceptedId(info, 'A', params, result);
      assert.notEqual(first.messageId, result.messageId);
      assert.equal(result.conversationId, first.conversationId);
      const back = await receive(sender, info, 'B', result);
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
