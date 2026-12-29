/** F24.04, including the withdrawal supplement. Attempt the author edit only in a separate, disposable group. */
import assert from 'node:assert/strict';
import { button, product } from './journey.mjs';
import { item } from './publication.mjs';
import { history } from './feed-comments.mjs';
import { authorText, preserved, room, thread, withdraw } from './post-room.mjs';

await product('F24.04', async ({ check }) => {
  await room(async session => {
    const { page, posts: [ref], call } = session;
    await check('action', async () => {
      const edit = button(item(page, ref.blockId), /^(编辑|请求改稿)$/);
      const offered = await edit.isVisible() && await edit.isEnabled();
      let refused = false;
      try {
        await call('conversations.block.edit', { ...ref, message: '已发布后的改写' });
      } catch (error) {
        if (!/NOT_AUTHORIZED|NOT_ALLOWED|PUBLISHED|FORBIDDEN/.test(error.message)) throw error;
        refused = true;
      }
      const current = (await history(session)).find(entry => entry.messageId === ref.blockId);
      console.log('published edit', { offered, refused, unchanged: current.message === authorText });
      assert.ok(!offered && refused && current.message === authorText);
    });
  }, { startInChat: true });
  await room(async session => {
    const ids = await thread(session);
    const before = (await history(session)).find(entry => entry.messageId === session.posts[0].blockId);
    const result = await withdraw(session);
    await check('outcome', async () => {
      assert.equal(before.message, authorText);
      await preserved(session, ids);
    });
    await check('recovery', async () => {
      assert.deepEqual(result, { prompted: true, copy: true, cancelled: true });
    });
  });
});
