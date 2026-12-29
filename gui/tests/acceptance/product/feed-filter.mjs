/** F25.04. Verify IDs, not just changing headers. */
import assert from 'node:assert/strict';
import { waitFor } from '../support/home.mjs';
import { button, feedPage, product } from './journey.mjs';
import { scopeChecks } from './feed-scope.mjs';
import { room } from './post-room.mjs';

await product('F25.04', async ({ check }) => {
  await room(async ({ page, posts: [first, other], cards: [card, second], call }) => {
    const feed = feedPage(page);
    const header = page.locator('.app-main > .ui-shell-page');
    const expected = async refs => {
      const ids = () => feed.locator('[data-block-key]').evaluateAll(nodes => nodes.map(n => n.dataset.blockKey));
      const keys = refs.map(r => r.conversationId + '/' + r.blockId);
      await waitFor(async () => (await ids()).length === refs.length, 'filtered cards', 5000);
      assert.deepEqual((await ids()).sort(), keys.sort());
    };
    const switchTo = async label => {
      await button(header, '筛选').click();
      await page.getByRole('menuitem', { name: label, exact: true }).click();
    };
    await check('action', async () => {
      await expected([first, other]);
      await button(card, /只看 #进度/).click();
      await expected([first]);
      await button(header, '退出筛选').click();
      await expected([first, other]);
      await button(second, /只看 #设计/).click();
      await expected([other]);
      await button(header, '退出筛选').click();
      await expected([first, other]);
    });
    await check('outcome', async () => {
      await button(card, /^喜欢/).click();
      await waitFor(async () => (await call('feed.blocks.get', first)).item.liked === true, 'liked persisted', 4000);
      await switchTo('我赞过的');
      await expected([first]);
      await switchTo('全部');
      await expected([first, other]);
    });
    await check('recovery', async () => {
      await switchTo('我的收藏');
      await feed.getByText('暂无符合筛选的动态。', { exact: true }).waitFor();
      await expected([]);
      await switchTo('全部');
      await expected([first, other]);
    });
  });
  await check('outcome', () => scopeChecks(check));
});
