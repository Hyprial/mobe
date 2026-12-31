/** F25.01. Use the original message and block IDs for both navigation and counts. */
import assert from 'node:assert/strict';
import { button, product } from './journey.mjs';
import { item, openPublished } from './publication.mjs';
import { authorText, commentCount, room, withdraw } from './post-room.mjs';
import { openActions } from './publication-actions.mjs';
import { memberFeed } from './member-feed.mjs';
import { joinedAccounts } from './notices.mjs';

async function author({ check }) {
  await room(async session => {
    const { page, posts: [ref], call } = session;
    const card = await openPublished(page, ref);
    await check('action', async () => {
      const { item } = await call('feed.blocks.get', ref);
      assert.equal(item.author.kind, 'user');
      assert.ok((await card.locator('.feed-card__publisher').innerText()).trim());
      assert.ok((await card.innerText()).includes('项目协作群'));
      assert.equal(await card.locator('.feed-card__summary').evaluate(e => e.firstChild.textContent), authorText);
      const left = query => card.locator(query).first().evaluate(e => e.getBoundingClientRect().x);
      const author = await left('.feed-card__publisher');
      const body = await left('.feed-card__summary');
      const icon = await left('.feed-card__actions button svg');
      const avatar = await left('.feed-card__head span');
      console.log('columns', { avatar, author, body, icon });
      assert.ok(avatar < author && Math.abs(author - body) <= 2 && Math.abs(icon - body) <= 2);
    });
    await check('outcome', async () => {
      assert.equal(await commentCount(card).innerText(), '0');
      assert.equal(await button(card, /^(喜欢|点赞)/).locator('.feed-card__count').innerText(), '0');
      assert.ok(await button(card, /^分享/).isVisible());
      const menu = await openActions(card, 'data-block-key', ref.conversationId + '/' + ref.blockId);
      await menu.getByRole('menuitem', { name: '收藏', exact: true }).waitFor();
    });
    await check('recovery', async () => {
      await page.keyboard.press('Escape');
      await withdraw(session);
      await session.chat();
      const original = item(page, ref.blockId);
      await original.getByRole('article').waitFor();
      assert.ok((await original.innerText()).includes(authorText));
      assert.equal(await button(original, '查看动态').count(), 0);
      const { entries } = await call('conversations.history', {
        conversationId: ref.conversationId, mode: 'tail', limit: 50,
      });
      const remaining = entries.filter(row => row.messageId === ref.blockId);
      assert.equal(remaining.length, 1);
      assert.equal(remaining[0].published, false);
      assert.equal(remaining[0].message, authorText);
      assert.deepEqual(remaining[0].tags, ['进度']);
    });
  }, { startInChat: true });
}

await product('F25.01', async steps => {
  try {
    await author(steps);
  } finally {
    await joinedAccounts(steps, memberFeed);
  }
});
