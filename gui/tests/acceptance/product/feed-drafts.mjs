/**
 * F25.11. Open a second prepared profile in the same browser tab and on
 * the same loopback origin. Keep the first user's other draft outstanding.
 * Each profile owns a separate home as required by account binding.
 */
import assert from 'node:assert/strict';
import { close, history, input, open, posted, send, submit } from './feed-comments.mjs';
import { productFeed } from './feed-session.mjs';

const firstText = '请补充本期上线时间';
const secondText = '下一期还有哪些风险？';

async function author({ call, posts }) {
  const { item } = await call('feed.blocks.get', posts[0]);
  assert.equal(item.author.kind, 'user');
  assert.ok(item.author.id);
  return item.author.id;
}

await productFeed('F25.11', async (visit, check) => {
  let firstAuthor;
  let origin;
  const done = await visit({}, async session => {
    const { cards: [first, second], posts } = session;
    firstAuthor = await author(session);
    origin = new URL(session.page.url()).origin;
    const before = await history(session);
    const opened = await check('action', async () => {
      await open(first);
      await input(first).fill(firstText);
      await close(first);
      await open(second);
      assert.equal(await input(second).inputValue(), '');
      await input(second).fill(secondText);
      await close(second);
      await open(first);
      assert.deepEqual(await history(session), before);
    });
    if (!opened) return false;
    return check('outcome', async () => {
      const { page } = session;
      await page.context().setOffline(true);
      try {
        await Promise.all([
          page.waitForEvent('requestfailed', r => r.url().endsWith('/conversations.post')),
          send(first).click(),
        ]);
        await first.locator('.feed-composer__notice').waitFor();
        assert.equal(await input(first).inputValue(), firstText);
        assert.deepEqual(await history(session), before);
      } finally {
        await page.context().setOffline(false);
      }
      await close(first);
      await open(first);
      await submit(first, firstText);
      await close(first);
      await open(first);
      assert.equal(await input(first).inputValue(), '');
      await first.getByText(firstText, { exact: true }).waitFor();
      await close(first);
      await open(second);
      assert.equal(await input(second).inputValue(), secondText);
      assert.equal((await history(session)).length, before.length + 1);
      await posted(session, firstText, posts[0].blockId);
    });
  });
  if (!done) return;
  await visit({ owner: 'feed-second-reader' }, async session => {
    assert.notEqual(await author(session), firstAuthor);
    assert.equal(new URL(session.page.url()).origin, origin);
    await check('recovery', async () => {
      for (const card of session.cards) {
        await open(card);
        assert.equal(await input(card).inputValue(), '');
        assert.equal(await card.getByText(secondText, { exact: true }).count(), 0);
        await close(card);
      }
      assert.equal((await history(session)).some(row => [firstText, secondText].includes(row.message)), false);
    });
  });
});
