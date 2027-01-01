/** F27.02. An independent read on this daemon is a control for #2914, not a second machine. */
import assert from 'node:assert/strict';
import { recentConversation } from '../support/browser.mjs';
import { delay } from '../support/home.mjs';
import { agentUnread } from './agent-unread.mjs';
import { from, product } from './journey.mjs';
import { memberUnread } from './member-unread.mjs';
import { badge, joinedAccounts, noticeDesk, snapshot } from './notices.mjs';
import { chatTotals, seedUnread } from './unread-state.mjs';

const seed = ipc => seedUnread(ipc, { publish: false });

async function localChecks({ check, block }) {
  await noticeDesk(2, async session => {
    const { page, ipc, fixture: { data } } = session;
    const original = await snapshot(ipc);
    await check('action', () => chatTotals(session, [1, 1]));
    await check('action', async () => {
      await recentConversation(page, data[0].conversationId).click();
      await chatTotals(session, [0, 1], data[0].conversationId);
      await badge(page, 2);
    });
    await check('outcome', async () => {
      await recentConversation(page, data[1].conversationId).click();
      await chatTotals(session, [0, 0], data[1].conversationId);
      assert.deepEqual(await snapshot(ipc), original);
      await badge(page, 2);
    });
  }, seed);
  await noticeDesk(2, async session => {
    await check('recovery', () => chatTotals(session, [1, 1]));
    await check('recovery', async () => {
      const { conversationId, blockId } = session.fixture.data[1];
      const mark = await session.ipc('conversations.read.mark', { from, conversationId, throughMessageId: blockId });
      assert.equal(mark.unreadCount, 0);
      await delay(11000);
      await chatTotals(session, [1, 0]);
      await badge(session.page, 2);
    });
  }, seed);
  await agentUnread({ check, block });
}

await product('F27.02', async steps => {
  try {
    await localChecks(steps);
  } finally {
    await joinedAccounts(steps, memberUnread);
  }
});
