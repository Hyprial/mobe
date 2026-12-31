/** F24.04. Probe each published edit in isolation, and withdraw from both user-facing entry points. */
import assert from 'node:assert/strict';
import { button, desktop, from, postCard } from './journey.mjs';
import { observedProduct } from './daily-result.mjs';
import { canWithdraw, cardMenu, confirmWithdrawal, editOffered } from './publication-actions.mjs';
import { whileRefreshing } from './pending-publication.mjs';
import { seedUnread } from './unread-state.mjs';
import { item, method, select } from './publication.mjs';
import { history, uniqueMessage } from './feed-comments.mjs';
import { authorText, openList, preserved, room, thread, withdraw } from './post-room.mjs';

async function locked(session, ref, changes) {
  const { page, call } = session;
  const read = async () => uniqueMessage(await history(session), ref.blockId);
  const before = await read();
  assert.equal(before.published, true);
  const offered = await editOffered(item(page, ref.blockId));
  let refused = false;
  try {
    await call('conversations.block.edit', { ...ref, ...changes });
  } catch (error) {
    if (!error.message.startsWith('{')) throw error;
    if (JSON.parse(error.message).code !== 'CALLER_NOT_AUTHORIZED') throw error;
    refused = true;
  }
  const current = await read();
  console.log('published edit', { field: Object.keys(changes)[0], offered, refused,
    sameBody: current?.message === before.message, sameTags: JSON.stringify(current?.tags) === JSON.stringify(before.tags) });
  assert.deepEqual(current, before);
  assert.ok(!offered && refused);
}

async function menuLocked(session, ref, card) {
  const { item: post } = await session.call('feed.blocks.get', ref);
  const before = session.count(method);
  await cardMenu(session.page, card, ref, post);
  assert.equal(session.count(method), before);
  assert.equal(session.count('conversations.block.edit'), 0);
}

async function otherAuthor(check) {
  await desktop({
    options: { env: { MOBE_USER_ID: undefined, MOBE_SENDER_AUTH_MODE: 'observe' } },
    seed: ipc => seedUnread(ipc),
  }, async ({ ipc, page, count, fixture: [ref] }) => {
    const { item: post } = await ipc('feed.blocks.get', { from, ...ref });
    if (post.author.kind !== 'agent') throw new Error('Independent author required');
    await check('action', async () => {
      await select(page, ref.conversationId);
      const source = item(page, ref.blockId);
      await source.waitFor();
      assert.equal(await editOffered(source), false);
      assert.equal(post.publishedBy.id, from);
      assert.equal(canWithdraw(ref, post), true);
      assert.equal(await button(source, '下架').count(), 1);
      await openList(page);
      const card = postCard(page, ref);
      await card.waitFor();
      await cardMenu(page, card, ref, post);
      assert.equal(count(method) + count('conversations.block.edit'), 0);
      console.log('another member’s published recap has no edit or revision action');
    });
  });
}

async function fromChat(session) {
  const { page, call, posts: [ref, other], cards } = session;
  const read = async () => uniqueMessage(await history(session), ref.blockId);
  const visible = async () => (await call('feed.blocks.list', { list: 'all' })).items.map(row => row.blockId);
  const ids = await thread(session);
  await session.chat();
  const initial = await read();
  assert.equal(initial.published, true);
  assert.ok((await visible()).includes(ref.blockId));
  const source = item(page, ref.blockId);
  const start = session.count(method);
  const { item: post } = await call('feed.blocks.get', ref);
  assert.ok(canWithdraw(ref, post));
  assert.equal(await editOffered(source), false);
  await confirmWithdrawal(session, ref, () => button(source, '下架').click(), async () => {
    assert.deepEqual(await read(), initial);
    assert.ok((await visible()).includes(ref.blockId));
    assert.ok(await source.isVisible());
    assert.equal(session.count('conversations.block.edit'), 0);
  });
  await button(source, '发布到动态').waitFor();
  const after = await read();
  assert.equal(after.published, false);
  assert.equal(after.message, initial.message);
  assert.deepEqual(after.tags, initial.tags);
  await preserved(session, ids);
  assert.deepEqual(await visible(), [other.blockId]);
  await openList(page);
  await cards[1].waitFor();
  assert.equal(await cards[0].count(), 0);
  assert.equal(session.count(method), start + 1);
}

await observedProduct('F24.04', async ({ check, block }) => {
  await room(async session => {
    await check('action', () => locked(session, session.posts[0], { message: '已发布后的改写' }));
    await check('action', () => locked(session, session.posts[1], { tags: ['改写'] }));
  }, { startInChat: true });
  await room(async session => {
    await check('action', () => menuLocked(session, session.posts[0], session.cards[0]));
    let ids, before;
    if (!await check('outcome', async () => {
      ids = await thread(session);
      before = uniqueMessage(await history(session), session.posts[0].blockId);
    })) {
      block('recovery', 'Original thread unavailable before withdrawal');
      return;
    }
    let result;
    await check('recovery', async () => {
      const attempt = await whileRefreshing(session, withdraw, block);
      assert.deepEqual(attempt.withdrawal, { prompted: true, copy: true, cancelled: true });
      if (!attempt.observed) block('recovery', 'Withdrawal verified without a completed stale-response check');
      result = attempt.withdrawal;
    });
    if (!result) {
      block('outcome', 'Feed withdrawal incomplete');
      return;
    }
    await check('outcome', async () => {
      assert.equal(before.message, authorText);
      assert.deepEqual(before.tags, ['进度']);
      await preserved(session, ids);
      const after = uniqueMessage(await history(session), session.posts[0].blockId);
      assert.deepEqual(after.tags, before.tags);
    });
  });
  await room(session => check('recovery', () => fromChat(session)));
  await otherAuthor(check);
});
