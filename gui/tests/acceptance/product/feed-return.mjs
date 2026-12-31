import assert from 'node:assert/strict';
import { recentConversation } from '../support/browser.mjs';
import { button } from './support/chat.mjs';
import { run, Unavailable } from './support/runtime.mjs';
import { openList, room } from './post-room.mjs';
import { item } from './publication.mjs';

await run({
  G15: async ({ step }) => {
    if (!process.env.MOBE_BIN || process.env.MOBE_NETWORK_ISOLATED !== '1') throw new Unavailable();
    await room(async ({ page, posts, cards }) => {
      const locate = async index => {
        const ref = posts[index];
        await button(cards[index], /^在对话中查看/).click();
        const selected = item(page, ref.blockId);
        await selected.and(page.locator('.chat-message--highlight')).waitFor({ timeout: 4000 });
        assert.equal(await page.locator('.chat-message--highlight').count(), 1);
        await recentConversation(page, ref.conversationId).first().waitFor();
      };
      await step('action', () => locate(1));
      await step('highlight', async () => {
        assert.notEqual(posts[0].blockId, posts[1].blockId);
        assert.equal(posts[0].conversationId, posts[1].conversationId);
        await item(page, posts[0].blockId).waitFor();
      });
      await step('outcome', async () => {
        await page.locator('.chat-message--highlight').waitFor({ state: 'detached' });
        assert.ok(await item(page, posts[1].blockId).isVisible());
      });
      await step('recovery', async () => {
        await openList(page);
        await locate(0);
      });
    }, { same: true });
  },
});
