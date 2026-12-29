/** F25.05. A disconnected request is a control for draft retention, not revocation. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { product } from './journey.mjs';
import { history, input, open, posted, send, submit } from './feed-comments.mjs';
import { authorText, commentCount, followUp, quoted, room } from './post-room.mjs';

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
      await session.chat();
      await quoted(page, id, ref.blockId, followUp, authorText);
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
    block('recovery', 'Posting-right revocation still requires a readable source on the other account');
  });
});
