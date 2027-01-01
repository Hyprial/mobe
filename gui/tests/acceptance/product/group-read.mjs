import assert from 'node:assert/strict';
import { openContacts, recentConversation } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { bubble, group, submit, token } from './support/chat.mjs';
import { fixture } from './support/fixture-3178.mjs';
import { beforeOpen, finishRead, readConfirmed, unreadCount, watchRead } from './support/conversation-checks.mjs';
import { run } from './support/runtime.mjs';

await run({
  'F10.08': ({ step }) => fixture('questions', async ({ views: [owner, member], info, control }) => {
    const { page, calls } = member;
    const row = recentConversation(page, info.group).first();
    const count = row.locator('.ui-list-row__badge');
    const writes = () => calls.filter(c => ['message.send', 'conversations.post'].includes(c.method));
    const incoming = await step('action', async () => {
      await group(owner, info);
      await group(member, info);
      await openContacts(page);
      const { result } = await submit(owner, token(), 'conversations.post');
      await waitFor(async () => await count.isVisible() && await count.evaluate(unreadCount) === '1', 'one unread');
      return result.messageId;
    });
    await step('visible', async () => {
      const trace = await row.evaluateHandle(watchRead, { group: info.group, id: incoming });
      try {
        const since = beforeOpen(calls, info.group, incoming);
        await group(member, info);
        await bubble(page, incoming).waitFor();
        const confirmed = async () => readConfirmed(calls, info.group, incoming, since,
          await trace.evaluate(state => state.events));
        await finishRead(confirmed, () => count.waitFor({ state: 'hidden' }));
      } finally {
        await trace.evaluate(state => state.close());
        await trace.dispose();
      }
    });
    await step('independent', async () => {
      await openContacts(owner.page);
      const { result } = await submit(member, token(), 'conversations.post');
      const badge = recentConversation(owner.page, info.group).first().locator('.ui-list-row__badge');
      await badge.waitFor();
      await openContacts(page);
      await group(member, info);
      await bubble(page, result.messageId).waitFor();
      await count.waitFor({ state: 'hidden' });
      assert.equal(await badge.evaluate(unreadCount), '1');
      assert.equal(await count.count(), 0);
    });
    const written = writes().length;
    await step('outcome', async () => {
      assert.equal(written, 1);
      await openContacts(page);
      await count.waitFor({ state: 'hidden' });
    });
    await step('recovery', async () => {
      assert.equal(await control('remove'), true);
      await row.waitFor({ state: 'detached', timeout: 30_000 });
      assert.equal(writes().length, written);
    });
  }),
});
