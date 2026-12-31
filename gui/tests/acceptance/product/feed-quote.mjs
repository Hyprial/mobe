/** F26.02. Verify the two quote relationships before and after removing just the feed listing. */
import assert from 'node:assert/strict';
import { observedProduct } from './daily-result.mjs';
import { history, uniqueMessage } from './feed-comments.mjs';
import { from } from './journey.mjs';
import { sharedPost } from './shared-post.mjs';
import { answer, authorText, followUp, openList, preserved, quoted, room, thread, withdraw } from './post-room.mjs';

await observedProduct('F26.02', async ({ check, block }) => {
  let linked = false;
  await room(async session => {
    const { page, posts: [ref], cards: [card] } = session;
    let ids;
    linked = await check('action', async () => {
      ids = await thread(session);
      const rows = await history(session);
      const source = uniqueMessage(rows, ref.blockId);
      const comment = uniqueMessage(rows, ids.parent);
      const reply = uniqueMessage(rows, ids.child);
      for (const message of [source, comment, reply]) {
        assert.equal(message.conversationId, ref.conversationId);
        assert.equal(message.from, from);
      }
      assert.equal(source.kind, 'recap');
      assert.equal(source.published, true);
      assert.equal(source.author, from);
      assert.equal(source.publishedBy, from);
      assert.equal(source.message, authorText);
      assert.equal(comment.message, followUp);
      assert.equal(comment.replyTo?.messageId, ref.blockId);
      assert.equal(reply.message, answer);
      assert.equal(reply.replyTo?.messageId, ids.parent);
      await session.chat();
      await quoted(page, ids.parent, ref.blockId, followUp, authorText);
      await quoted(page, ids.child, ids.parent, answer, followUp);
    });
    if (!linked) return;
    await check('outcome', async () => {
      await openList(page);
      await card.waitFor();
      const result = await withdraw(session);
      await preserved(session, ids);
      console.log('original and both quote relationships retained after withdrawal');
      assert.equal(result.prompted, true);
    });
  });
  if (!linked) {
    block('outcome', 'Original quote chain not established');
    block('recovery', 'Original quote chain not established');
    return;
  }
  const peer = await sharedPost({ quotes: true });
  if (peer.stage === 'withdrawn-quote-lost' || peer.stage === 'quote-still-readable') {
    await check('recovery', async () => assert.fail(peer.stage));
  } else if (peer.stage === 'waiting-for-withdrawal') {
    block('recovery', 'Reader has not confirmed withdrawal of this post. No member removed.');
  } else if (peer.stage === 'quote-removed') {
    await check('recovery', async () => assert.ok(peer.authorRetained && peer.denied));
  } else {
    block('recovery', 'Both participants must see the same post and quote chain before revocation');
  }
});
