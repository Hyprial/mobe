/** F25.06. Two possible parent comments, a cancelled reply and a deliberate reselection. */
import assert from 'node:assert/strict';
import { verifyReader } from './shared-post.mjs';
import { button, product } from './journey.mjs';
import { input, open, posted, submit } from './feed-comments.mjs';
import { answer, commentCount, followUp, quoted, replies, room } from './post-room.mjs';

await product('F25.06', async ({ check, block }) => {
  await room(async session => {
    const { page, cards: [card], posts: [ref] } = session;
    const other = '另一条待处理评论';
    await open(card);
    for (const text of [followUp, other]) {
      await input(card).fill(text);
      await submit(card, text);
    }
    const parent = await posted(session, followUp, ref.blockId);
    const sibling = await posted(session, other, ref.blockId);
    assert.notEqual(parent, sibling);
    const select = text => button(replies(card).filter({ hasText: text }).first(), '回复').click();
    await check('action', async () => {
      await select(other);
      await input(card).fill(answer);
      await button(card, '取消回复').click();
      assert.equal(await input(card).inputValue(), answer);
      assert.equal(await card.locator('.feed-composer__reply-to').count(), 0);
      await select(followUp);
      await submit(card, answer);
    });
    await check('outcome', async () => {
      const id = await posted(session, answer, parent);
      const offset = text => card.getByText(text, { exact: true }).and(card.locator('.feed-reply__text')).evaluate(e => e.getBoundingClientRect().x);
      assert.equal(await commentCount(card).innerText(), '3');
      const [first, second, child] = await Promise.all([followUp, other, answer].map(offset));
      console.log('comment columns', { first, second, child });
      await session.chat();
      await quoted(page, id, parent, answer, followUp);
      assert.ok(child > first && first === second);
    });
  });
  await verifyReader('reply', check, block);
});
