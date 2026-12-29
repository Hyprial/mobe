/** Messages from an isolated Agent, with sender observation limited to the fixture daemon. */
import assert from 'node:assert/strict';
import { recentConversation } from '../support/browser.mjs';
import { delay } from '../support/home.mjs';
import { bar, button, feedPage, from } from './journey.mjs';

export async function seedUnread(ipc, { publish = true, sameGroup = false } = {}) {
  const { agent } = await ipc('agent.create', { name: 'team-bot' });
  const { targetUri } = (await ipc('targets', { kind: 'agent' })).targets.find(r => r.agentId === agent.agentId);
  const posts = [];
  for (const [i, title] of ['协作甲群', '协作乙群'].entries()) {
    const { conversationId } = sameGroup && i ? posts[0] : await ipc('conversations.create', {
      from, title, members: [agent.agentId], idempotencyKey: 'unread-group-' + i,
    });
    if (publish && !(sameGroup && i)) {
      await ipc('conversations.members.publish.set', { from, conversationId, memberId: agent.agentId, canPublish: true });
    }
    const message = title + '工作进度';
    const { messageId: blockId } = await ipc('message.send', {
      from: targetUri, conversationId, message, summary: message, idempotencyKey: 'unread-post-' + i,
      ...(publish ? { kind: 'recap', tags: ['测试'] } : {}),
    });
    const ref = { conversationId, blockId };
    if (publish) {
      const result = await ipc('feed.blocks.publish', { ...ref, from, published: true });
      assert.equal(result.published, true);
    }
    posts.push(ref);
  }
  return posts;
}

export const feedButton = page => button(bar(page), /^动态/);
export const feedDot = page => feedButton(page).locator('.app-sidebar__dot');
export const feedCards = page => feedPage(page).locator('[data-block-key]');
export const showFeed = async page => {
  await page.setViewportSize({ width: 1280, height: 430 });
  await feedButton(page).click();
  await feedCards(page).first().waitFor();
};

export async function unreadFeed(ipc) {
  const list = (await ipc('feed.blocks.list', { from, list: 'all', limit: 12 })).items;
  const flag = (await ipc('feed.blocks.status', { from })).hasUnreadPosts;
  assert.equal(list.length, 2);
  const remaining = list.filter(post => post.unread).map(post => post.blockId);
  assert.equal(flag, remaining.length > 0);
  return remaining;
}

export async function unreadChats({ ipc, fixture: { data } }) {
  const conversationIds = data.map(ref => ref.conversationId);
  const { items } = await ipc('conversations.unread.list', { from, conversationIds });
  return conversationIds.map(id => items.find(entry => entry.conversationId === id)?.unreadCount ?? 0);
}

export async function badges(session) {
  const values = [];
  for (const ref of session.fixture.data) {
    const row = recentConversation(session.page, ref.conversationId);
    await row.waitFor();
    values.push(Number((await row.locator('.ui-list-row__badge > [aria-hidden="true"]').allTextContents())[0] ?? 0));
  }
  return values;
}

export async function chatTotals(session, expected) {
  await delay(1400);
  const backend = await unreadChats(session);
  const visible = await badges(session);
  console.log('chat totals', { backend, visible });
  assert.deepEqual(backend, expected);
  assert.deepEqual(visible, expected);
}
