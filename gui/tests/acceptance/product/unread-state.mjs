/** Messages from an isolated Agent, with sender observation limited to the fixture daemon. */
import assert from 'node:assert/strict';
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

export function orderedUnread(conversationIds, items) {
  assert.ok(Array.isArray(items) && items.length === conversationIds.length);
  assert.equal(new Set(conversationIds).size, conversationIds.length);
  return conversationIds.map(id => {
    assert.ok(typeof id === 'string' && id.length > 0);
    const matching = items.filter(row => row?.conversationId === id);
    assert.equal(matching.length, 1);
    const [row] = matching;
    assert.ok(Number.isSafeInteger(row.unreadCount) && row.unreadCount >= 0);
    return row;
  });
}

export async function unreadChats({ ipc, fixture: { data } }) {
  const conversationIds = data.map(ref => ref.conversationId);
  const { items } = await ipc('conversations.unread.list', { from, conversationIds });
  return orderedUnread(conversationIds, items).map(row => row.unreadCount);
}

function sidebar(root, ids) {
  const visible = node => node.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) &&
    node.getBoundingClientRect().width > 0 && node.getBoundingClientRect().height > 0;
  const one = nodes => nodes.length === 1 && visible(nodes[0]) ? nodes[0] : null;
  const nav = one(root.querySelectorAll('[data-recents]'));
  if (!nav?.matches('nav[aria-label="最近对话"][data-recents="ready"]') || !visible(root)) return null;
  if (nav.querySelector('.recents__error')) return null;
  const rows = [...nav.querySelectorAll('[data-conversation-id]')];
  const counts = ids.map(id => {
    const row = one(rows.filter(entry => entry.dataset.conversationId === id));
    if (!row?.dataset.objectId?.trim()) return null;
    const button = one(row.querySelectorAll('button.ui-list-row'));
    if (!button) return null;
    const badges = button.querySelectorAll('.ui-list-row__badge');
    if (!badges.length) return 0;
    const mark = one(badges);
    const number = mark && one(mark.querySelectorAll(':scope > [aria-hidden="true"]'));
    const text = number?.innerText.trim();
    return /^[1-9]\d*$/.test(text) && Number.isSafeInteger(Number(text)) ? Number(text) : null;
  });
  const selected = rows.filter(row => row.querySelector('button[aria-current="true"]'))
    .map(row => row.dataset.conversationId);
  const candidates = [...root.querySelectorAll('*')].filter(node =>
    node instanceof HTMLElement && !node.closest('li, button, [role="button"], .app-sidebar__identity, .app-sidebar__footer, .app-sidebar__toolbar') &&
    !node.contains(nav) && visible(node) && /^会话未读/.test(node.innerText.trim()));
  const labels = candidates.filter(node => !candidates.some(child => child !== node && node.contains(child)));
  const label = one(labels)?.innerText.trim().match(/^会话未读 · ([1-9]\d*)$/);
  const total = !labels.length ? 0 : label && Number.isSafeInteger(Number(label[1])) ? Number(label[1]) : null;
  return { counts, total, selected };
}

export async function sidebarCounts(page, ids) {
  const root = bar(page);
  if (await root.count() !== 1) return null;
  return root.evaluate(sidebar, ids);
}

export function assertSidebar(view, expected, active, total = expected.reduce((sum, n) => sum + n, 0)) {
  assert.deepEqual(view?.counts, expected);
  assert.equal(view.total, total);
  if (active !== undefined) assert.deepEqual(view.selected, [active]);
}

export function pairedCounts(view, expected, initialTotal, active) {
  if (!view || !Array.isArray(view.counts) || view.counts.length !== expected.length ||
      !view.counts.every((count, i) => count === expected[i]) ||
      !Number.isSafeInteger(view.total) || view.total < expected[0] + expected[1]) return false;
  if (active !== undefined && (view.selected.length !== 1 || view.selected[0] !== active)) return false;
  if (expected[1] === 1) return initialTotal === undefined;
  return Number.isSafeInteger(initialTotal) && initialTotal >= 2 && view.total === initialTotal - 1;
}

export async function chatTotals(session, expected, active) {
  await delay(1400);
  const backend = await unreadChats(session);
  const view = await sidebarCounts(session.page, session.fixture.data.map(row => row.conversationId));
  console.log('chat totals', { backend, visible: view?.counts, total: view?.total });
  assert.deepEqual(backend, expected);
  assertSidebar(view, expected, active);
}
