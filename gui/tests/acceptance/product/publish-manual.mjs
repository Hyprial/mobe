/** F24.01. Separate attribution, repeated confirmation and a disconnected write. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { button, from, product } from './journey.mjs';
import { item, listed, method, openPublished, publish, sendRecap, text, verifySingle, writer } from './publication.mjs';

await product('F24.01', async ({ check }) => {
  await writer(async session => {
    const { page, ipc, group } = session;
    const row = await sendRecap(session);
    await check('action', async () => {
      const recap = item(page, row.messageId);
      const ordinary = item(page, session.originals[0].messageId);
      assert.equal(await recap.getAttribute('data-author'), 'me');
      const right = node => node.evaluate(el => el.getBoundingClientRect().right);
      const delta = await right(recap.locator('article')) - await right(ordinary.locator('.chat-message__bubble'));
      console.log('author alignment delta', delta);
      assert.ok(Math.abs(delta) <= 3);
      assert.equal(session.count(method), 0);
      assert.equal((await listed(session, { conversationId: group, blockId: row.messageId })).length, 0);
    });
    await check('outcome', async () => {
      const ref = await publish(session, row);
      const { publishedAtMs, publishedBy } = await ipc(method, { ...ref, from, published: true });
      const repeat = await ipc(method, { ...ref, from, published: true });
      assert.equal(repeat.publishedAtMs, publishedAtMs);
      assert.equal(publishedBy.kind, 'user');
      const post = await verifySingle(session, ref);
      assert.equal(post.author.id, publishedBy.id);
      assert.equal(session.count(method), 1);
      const card = await openPublished(page, ref);
      const summary = card.locator('.feed-card__summary');
      assert.equal(await summary.evaluate(el => el.firstChild.textContent), text);
      assert.deepEqual(await summary.locator('.feed-card__tag').allTextContents(), ['#进度', '#发布']);
    });
  });
  await writer(async session => {
    const { page, group } = session;
    const row = await sendRecap(session);
    await check('recovery', async () => {
      const target = item(page, row.messageId);
      await page.context().setOffline(true);
      try {
        const failed = page.waitForEvent('requestfailed', request => request.url().endsWith('/' + method));
        await Promise.all([failed, button(target, '发布到动态').click()]);
        await delay(500);
        assert.equal((await listed(session, { conversationId: group, blockId: row.messageId })).length, 0);
        assert.equal((await session.history()).find(entry => entry.messageId === row.messageId).published, false);
        assert.equal(await button(target, '查看动态').count(), 0);
      } finally {
        await page.context().setOffline(false);
      }
    });
  });
});
