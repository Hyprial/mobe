/** F25.05. A disconnected request is a control for draft retention, not revocation. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { verifyReader } from './shared-post.mjs';
import { button, product } from './journey.mjs';
import { history, input, open, posted, send, submit } from './feed-comments.mjs';
import { authorText, commentCount, followUp, quoted, replies, room } from './post-room.mjs';

await product('F25.05', async ({ check, block }) => {
  await room(async session => {
    const { page, posts: [ref], cards: [card, other], call } = session;
    await open(card);
    const before = await history(session);
    await check('action', async () => {
      assert.equal(await page.getByRole('dialog').count(), 0);
      assert.equal(await commentCount(card).innerText(), '0');
      assert.equal(await input(other).count(), 0);
      await input(card).fill(followUp);
      await submit(card, followUp);
    });
    await check('outcome', async () => {
      const id = await posted(session, followUp, ref.blockId);
      assert.equal((await history(session)).length, before.length + 1);
      assert.equal(await commentCount(card).innerText(), '1');
      assert.equal(await commentCount(other).innerText(), '0');
      assert.deepEqual((await call('feed.blocks.replies.list', ref)).replies.map(r => r.messageId), [id]);
      const comment = replies(card).filter({ hasText: followUp });
      assert.equal(await comment.count(), 1);
      assert.equal(await replies(card).last().locator('.feed-reply__text').innerText(), followUp);
      await comment.hover();
      const back = button(comment, /回到群|在对话中查看|定位到对话|回到聊天|查看原消息/);
      const available = await back.count() === 1 && await back.isVisible();
      console.log('comment navigation', { available });
      if (available) await back.click();
      else await session.chat();
      await quoted(page, id, ref.blockId, followUp, authorText);
      assert.ok(available, 'A sidebar jump cannot replace the comment navigation button');
    });
  });
  await room(async session => {
    const { page, cards: [card] } = session;
    await open(card);
    const before = await history(session);
    await check('recovery', async () => {
      await input(card).fill(followUp);
      await page.context().setOffline(true);
      try {
        await Promise.all([
          page.waitForEvent('requestfailed', r => r.url().endsWith('/conversations.post')),
          send(card).click(),
        ]);
        await card.locator('.feed-composer__notice').waitFor();
        assert.equal(await input(card).inputValue(), followUp);
      } finally {
        await page.context().setOffline(false);
      }
      await delay(800);
      assert.deepEqual(await history(session), before);
      assert.equal(session.count('conversations.post'), 1);
    });
  });
  await verifyReader('comment', check, block);
});
