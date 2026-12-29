/** F25.01. Use the original message and block IDs for both navigation and counts. */
import assert from 'node:assert/strict';
import { button, product } from './journey.mjs';
import { openPublished } from './publication.mjs';
import { authorText, commentCount, room } from './post-room.mjs';

await product('F25.01', async ({ check, block }) => {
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
      const more = button(card, /更多|动态菜单/);
      assert.ok(await more.isVisible());
      await more.click();
      await page.getByRole('menuitem', { name: '收藏', exact: true }).waitFor();
    });
    block('recovery', 'Viewer access change depends on the shared post in F26.04');
  }, { startInChat: true });
});
