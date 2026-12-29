/** All content comes from a real group. Keep the two source IDs and both publish states for independent verification. */
import assert from 'node:assert/strict';
import { recentConversation } from '../support/browser.mjs';
import { delay, waitFor } from '../support/home.mjs';
import { bar, button, desktop, from, postCard } from './journey.mjs';
import { item, readyGroups } from './publication.mjs';
import { history, input, open, posted, submit } from './feed-comments.mjs';

export const authorText = '请核对原始周报';
export const followUp = '原始周报的进度已确认';
export const answer = '下周将继续更新';
export const replies = card => card.locator('.feed-reply');
export const commentCount = card => button(card, /^评论/).locator('.feed-card__count');
export const openList = page => button(bar(page), /^动态/).click();

export function room(visit, { same = false, startInChat = false } = {}) {
  return desktop({
    seed: async ipc => {
      const { groups: [conversationId] } = await readyGroups(ipc);
      const posts = [];
      for (const i of [0, 1]) {
        const message = !i || same ? authorText : '另一个项目的安排';
        const { messageId: blockId } = await ipc('conversations.post', {
          from, conversationId, message, summary: message, tags: [i ? '设计' : '进度'],
          kind: 'recap', idempotencyKey: 'published-group-recap-' + i,
        });
        const ref = { conversationId, blockId };
        assert.equal((await ipc('feed.blocks.publish', { from, ...ref, published: true })).published, true);
        posts.push(ref);
      }
      assert.notEqual(posts[0].blockId, posts[1].blockId);
      return posts;
    },
  }, async session => {
    const { page, fixture: posts, ipc } = session;
    const call = (method, params) => ipc(method, { from, ...params });
    const cards = posts.map(ref => postCard(page, ref));
    const chat = async () => {
      await recentConversation(page, posts[0].conversationId).click();
      await item(page, posts[0].blockId).waitFor();
    };
    if (startInChat) await chat();
    else {
      await openList(page);
      await Promise.all(cards.map(card => card.waitFor()));
    }
    await visit({ ...session, posts, cards, call, chat });
  });
}

export async function thread(session) {
  const { cards: [card], posts: [ref] } = session;
  await open(card);
  await input(card).fill(followUp);
  await submit(card, followUp);
  const parent = await posted(session, followUp, ref.blockId);
  await button(replies(card).filter({ hasText: followUp }), '回复').click();
  await input(card).fill(answer);
  await submit(card, answer);
  const child = await posted(session, answer, parent);
  assert.notEqual(parent, child);
  return { parent, child };
}

export async function quoted(page, message, parent, body, source) {
  const target = item(page, message);
  await target.waitFor();
  const quote = target.locator('[data-quote-id="' + parent + '"]');
  await quote.waitFor();
  assert.ok((await quote.locator('.chat-message__quote-author').innerText()).trim());
  assert.ok((await quote.locator('.chat-message__quote-text').innerText()).includes(source));
  assert.ok((await target.innerText()).includes(body));
}

export async function preserved(session, { parent, child }) {
  const { page, posts: [ref] } = session;
  const rows = await history(session);
  const original = rows.find(r => r.messageId === ref.blockId);
  assert.equal(original.message, authorText);
  assert.equal(original.published, false);
  assert.equal(rows.find(r => r.messageId === parent).replyTo.messageId, ref.blockId);
  assert.equal(rows.find(r => r.messageId === child).replyTo.messageId, parent);
  await session.chat();
  const source = item(page, ref.blockId);
  await source.getByRole('article').waitFor();
  assert.ok((await source.innerText()).includes(authorText));
  await quoted(page, parent, ref.blockId, followUp, authorText);
  await quoted(page, child, parent, answer, followUp);
}

export async function withdraw(session) {
  const { page, call, posts: [ref, second], cards: [card, other] } = session;
  const visible = async () => (await call('feed.blocks.list', { list: 'all' })).items.map(row => row.blockId);
  assert.equal((await visible()).length, 2);
  const method = 'feed.blocks.publish';
  const count = () => session.count(method);
  const start = count();
  await button(card, /^(更多|动态菜单|下架)/).first().click();
  const menu = page.getByRole('menuitem', { name: '下架', exact: true });
  if (await menu.isVisible()) await menu.click();
  const dialog = page.getByRole('dialog').filter({ hasText: '下架' });
  await waitFor(async () => await dialog.isVisible() || count() > start, 'prompt or direct withdrawal', 4000);
  const prompted = await dialog.isVisible();
  let copy = false;
  let cancelled = false;
  if (prompted) {
    copy = (await dialog.innerText()).includes('下架后，动态列表将不再显示这条内容。聊天里的原文和引用仍可见。');
    assert.equal(count(), start);
    await button(dialog, '取消').click();
    await delay(250);
    cancelled = await card.isVisible() && (await visible()).includes(ref.blockId) && count() === start;
    assert.ok(cancelled);
    await button(card, /^(更多|动态菜单|下架)/).first().click();
    if (await menu.isVisible()) await menu.click();
    await button(dialog, /^(确认下架|下架)$/).click();
  }
  await card.waitFor({ state: 'detached' });
  assert.ok(await other.isVisible());
  assert.deepEqual(await visible(), [second.blockId]);
  assert.equal(count(), start + 1);
  console.log('withdrawal', { prompted, copy, cancelled, remaining: 1 });
  return { prompted, copy, cancelled };
}
