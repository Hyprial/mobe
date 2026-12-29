/**
 * F25.11. Check per-post recovery and successful submission, then use a
 * shared post to verify a round trip through a different account.
 */
import assert from 'node:assert/strict';
import { close, history, input, open, posted, send, submit } from './feed-comments.mjs';
import { productFeed } from './feed-session.mjs';
import { sharedPost } from './shared-post.mjs';

const firstText = '请补充本期上线时间';
const secondText = '下一期还有哪些风险？';

async function author({ call, posts }) {
  const { item } = await call('feed.blocks.get', posts[0]);
  assert.equal(item.author.kind, 'user');
  assert.ok(item.author.id);
  return item.author.id;
}

await productFeed('F25.11', async (visit, check) => {
  const done = await visit({}, async session => {
    const { cards: [first, second], posts } = session;
    await author(session);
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
  const scope = await sharedPost({ comment: true });
  if (scope.stage !== 'comment-scope') {
    console.log('F25.11 recovery BLOCKED: both accounts need the same post and organization on one origin');
    return;
  }
  await check('recovery', async () => assert.equal(scope.verified, true));
});
