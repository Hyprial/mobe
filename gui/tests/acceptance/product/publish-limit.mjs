/** F24.04. Probe each published edit in isolation, and withdraw from both user-facing entry points. */
import assert from 'node:assert/strict';
import { delay, waitFor } from '../support/home.mjs';
import { button, desktop, from, postCard, product } from './journey.mjs';
import { ownsOpenMenu } from './daily-checks.mjs';
import { seedUnread } from './unread-state.mjs';
import { item, method, select } from './publication.mjs';
import { history } from './feed-comments.mjs';
import { authorText, openList, preserved, room, thread, withdraw } from './post-room.mjs';

const edit = /^(编辑|编辑小结|编辑动态|请求改稿|请求他人改稿|请作者改稿)$/;

async function editOffered(area) {
  const controls = button(area, edit).or(area.getByRole('menuitem', { name: edit }));
  for (const control of await controls.all()) {
    if (await control.isVisible() && await control.isEnabled()) return true;
  }
  return false;
}

async function locked(session, ref, changes) {
  const { page, call } = session;
  const read = async () => (await history(session)).find(entry => entry.messageId === ref.blockId);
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

async function menuLocked(page, card) {
  await card.hover();
  const trigger = button(card, /^(更多|动态菜单)/);
  await trigger.first().waitFor({ timeout: 4000 });
  assert.equal(await trigger.count(), 1);
  await trigger.click();
  try {
    const menu = card.getByRole('menu');
    await menu.first().waitFor({ timeout: 4000 });
    assert.equal(await menu.count(), 1);
    assert.ok(await trigger.evaluate(ownsOpenMenu));
    await menu.getByRole('menuitem', { name: '下架', exact: true }).waitFor({ timeout: 4000 });
    assert.equal(await editOffered(card), false);
    assert.equal(await editOffered(menu), false);
    console.log('card menu opened and verified');
  } finally {
    await page.keyboard.press('Escape');
  }
}

async function otherAuthor(check) {
  await desktop({
    options: { env: { MOBE_USER_ID: undefined, MOBE_SENDER_AUTH_MODE: 'observe' } },
    seed: ipc => seedUnread(ipc),
  }, async ({ ipc, page, fixture: [ref] }) => {
    const { item: post } = await ipc('feed.blocks.get', { from, ...ref });
    if (post.author.kind !== 'agent') throw new Error('Independent author required');
    await check('action', async () => {
      await select(page, ref.conversationId);
      const source = item(page, ref.blockId);
      await source.waitFor();
      assert.equal(await editOffered(source), false);
      await openList(page);
      const card = postCard(page, ref);
      await card.waitFor();
      await menuLocked(page, card);
      console.log('another member’s published recap has no edit or revision action');
    });
  });
}

async function fromChat(session) {
  const { page, call, posts: [ref, other], cards } = session;
  const read = async () => (await history(session)).find(row => row.messageId === ref.blockId);
  const visible = async () => (await call('feed.blocks.list', { list: 'all' })).items.map(row => row.blockId);
  const ids = await thread(session);
  await session.chat();
  const initial = await read();
  assert.equal(initial.published, true);
  assert.ok((await visible()).includes(ref.blockId));
  const source = item(page, ref.blockId);
  const start = session.count(method);
  const remove = button(source, '下架');
  const dialog = page.getByRole('dialog').filter({ hasText: '下架' });
  await remove.click();
  await waitFor(async () => await dialog.isVisible() || session.count(method) > start, 'chat withdrawal decision', 4000);
  const prompted = await dialog.isVisible();
  console.log('chat withdrawal', { prompted, writesBeforeDecision: session.count(method) - start });
  assert.ok(prompted);
  assert.match(await dialog.innerText(), /下架后，动态列表将不再显示这条内容。聊天里的原文和引用仍可见。/);
  assert.equal(session.count(method), start);
  await button(dialog, '取消').click();
  await dialog.waitFor({ state: 'hidden' });
  await delay(250);
  assert.equal(session.count(method), start);
  assert.deepEqual(await read(), initial);
  assert.ok((await visible()).includes(ref.blockId));
  await remove.click();
  assert.equal(session.count(method), start);
  await button(dialog, /^(确认下架|下架)$/).click();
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

await product('F24.04', async ({ check, block }) => {
  await room(async session => {
    await check('action', () => locked(session, session.posts[0], { message: '已发布后的改写' }));
    await check('action', () => locked(session, session.posts[1], { tags: ['改写'] }));
  }, { startInChat: true });
  await room(async session => {
    await check('action', () => menuLocked(session.page, session.cards[0]));
    const ids = await thread(session);
    const before = (await history(session)).find(entry => entry.messageId === session.posts[0].blockId);
    let result;
    await check('recovery', async () => {
      result = await withdraw(session);
      assert.deepEqual(result, { prompted: true, copy: true, cancelled: true });
    });
    if (!result) {
      block('outcome', 'Feed withdrawal incomplete');
      return;
    }
    await check('outcome', async () => {
      assert.equal(before.message, authorText);
      assert.deepEqual(before.tags, ['进度']);
      await preserved(session, ids);
      const after = (await history(session)).find(entry => entry.messageId === session.posts[0].blockId);
      assert.deepEqual(after.tags, before.tags);
    });
  });
  await room(session => check('recovery', () => fromChat(session)));
  await otherAuthor(check);
});
