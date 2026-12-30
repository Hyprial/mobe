/** Installed group UI and independent daemon reads for manual publication. */
import assert from 'node:assert/strict';
import { chatPage, recentConversation } from '../support/browser.mjs';
import { delay, waitFor } from '../support/home.mjs';
import { button, desktop, from, postCard } from './journey.mjs';

export const item = (page, id) => chatPage(page).locator('li[data-message-id="' + id + '"]');
export const field = page => chatPage(page).getByRole('textbox', { name: '发消息', exact: true });
export const labels = page => chatPage(page).getByRole('textbox', { name: '小结标签', exact: true });
export const mode = page => button(chatPage(page), '发小结');
export const submit = page => button(chatPage(page), '发送');
export const text = '隔离项目手动发布';
export const tags = '进度, 发布';
export const method = 'feed.blocks.publish';

export async function conversation(ipc, conversationId) {
  return (await ipc('conversations.history', { from, conversationId, mode: 'tail', limit: 50 })).entries;
}

export async function readyGroups(ipc) {
  const { agent } = await ipc('agent.create', { name: 'team-bot' });
  const groups = [];
  for (const [i, title] of ['项目协作群', '其他测试群'].entries()) {
    const { conversationId } = await ipc('conversations.create', {
      from, title, members: [agent.agentId], idempotencyKey: 'publication-group-' + i,
    });
    groups.push(conversationId);
  }
  const originals = [];
  for (const i of [0, 1]) {
    const message = '普通消息，第' + (i + 1) + '条';
    const { messageId } = await ipc('conversations.post', {
      from, conversationId: groups[0], message, summary: message, idempotencyKey: 'publication-original-' + i,
    });
    originals.push({ messageId, message });
  }
  return { groups, originals, agentId: agent.agentId };
}

export async function select(page, id) {
  await recentConversation(page, id).click();
  await field(page).waitFor();
  await waitFor(async () => await recentConversation(page, id).isVisible(), 'group selected', 3000);
}

export async function writer(visit, options = {}) {
  return desktop({ seed: readyGroups, options }, async session => {
    const { groups: [group], originals } = session.fixture;
    await select(session.page, group);
    await item(session.page, originals[1].messageId).waitFor();
    return visit({ ...session, group, originals, history: () => conversation(session.ipc, group) });
  });
}

export async function compose(page, message = text) {
  if (!await labels(page).count()) await mode(page).click();
  await labels(page).fill(tags);
  await field(page).fill(message);
}

export async function sendRecap(session, message = text) {
  const { page, history } = session;
  await compose(page, message);
  await submit(page).click();
  await chatPage(page).getByRole('article', { name: 'Recap' }).filter({ hasText: message }).waitFor();
  const entries = (await history()).filter(row => row.message === message);
  assert.equal(entries.length, 1);
  const [row] = entries;
  assert.equal(row.kind, 'recap');
  assert.deepEqual(row.tags, ['进度', '发布']);
  return row;
}

export async function listed(session, ref) {
  const { items } = await session.ipc('feed.blocks.list', { from, list: 'all', limit: 20 });
  return items.filter(row => row.conversationId === ref.conversationId && row.blockId === ref.blockId);
}

export async function verifySingle(session, ref) {
  const rows = (await session.history()).filter(row => row.messageId === ref.blockId);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].published, true);
  assert.equal((await listed(session, ref)).length, 1);
  const { item: post } = await session.ipc('feed.blocks.get', { from, ...ref });
  assert.equal(post.author.kind, 'user');
  assert.equal(post.blockId, ref.blockId);
  assert.equal(post.conversationId, session.group);
  return post;
}

export async function publishFromCard(session, row) {
  const { page, group } = session;
  const ref = { conversationId: group, blockId: row.messageId };
  const recap = item(page, row.messageId);
  if (!row.published) await button(recap, '发布到动态').click();
  const confirm = button(page, '确认发布');
  await delay(250);
  if (await confirm.isVisible()) await confirm.click();
  await button(recap, '查看动态').waitFor();
  return ref;
}

export async function publish(session, row) {
  const ref = await publishFromCard(session, row);
  await verifySingle(session, ref);
  return ref;
}

export async function openPublished(page, ref) {
  await button(item(page, ref.blockId), '查看动态').click();
  const card = postCard(page, ref);
  await card.waitFor();
  assert.ok(await card.locator('.feed-card__summary').isVisible());
  return card;
}
