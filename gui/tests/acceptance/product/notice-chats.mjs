/** F27.02. An independent read on this daemon is a control for #2914, not a second machine. */
import assert from 'node:assert/strict';
import { recentConversation } from '../support/browser.mjs';
import { delay } from '../support/home.mjs';
import { from, product } from './journey.mjs';
import { badge, noticeDesk, snapshot } from './notices.mjs';
import { chatTotals, seedUnread } from './unread-state.mjs';

const seed = ipc => seedUnread(ipc, { publish: false });

await product('F27.02', async ({ check, block }) => {
  await noticeDesk(2, async session => {
    const { page, ipc, fixture: { data } } = session;
    const original = await snapshot(ipc);
    await check('action', async () => {
      await chatTotals(session, [1, 1]);
      await recentConversation(page, data[0].conversationId).click();
      await chatTotals(session, [0, 1]);
      await badge(page, 2);
    });
    await check('outcome', async () => {
      await recentConversation(page, data[1].conversationId).click();
      await chatTotals(session, [0, 0]);
      assert.deepEqual(await snapshot(ipc), original);
      await badge(page, 2);
    });
  }, seed);
  await noticeDesk(2, async session => {
    await check('recovery', async () => {
      await chatTotals(session, [1, 1]);
      const { conversationId, blockId } = session.fixture.data[1];
      const mark = await session.ipc('conversations.read.mark', { from, conversationId, throughMessageId: blockId });
      assert.equal(mark.unreadCount, 0);
      await delay(11000);
      await chatTotals(session, [1, 0]);
      await badge(session.page, 2);
    });
    block('recovery', 'Two physical devices required to confirm cross-device synchronization (#2914)');
  }, seed);
});
