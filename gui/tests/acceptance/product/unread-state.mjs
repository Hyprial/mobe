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
  const controls = 'li, button, a, [role="button"], [role="menu"], [role="menuitem"], [role="toolbar"], ' +
    '.app-sidebar__identity, .app-sidebar__footer, .app-sidebar__toolbar';
  const transparent = value => value === 'transparent' || /^rgba\(.*?,\s*0\)$/.test(value);
  const clip = value => value && value !== 'visible';
  const textBox = (element, button) => {
    const outer = root.getBoundingClientRect();
    let left = Math.max(0, outer.left), right = Math.min(window.innerWidth, outer.right);
    let top = Math.max(0, outer.top), bottom = Math.min(window.innerHeight, outer.bottom);
    if (!button) bottom = Math.min(bottom, nav.getBoundingClientRect().top);
    let hit = element;
    for (let el = element; el; el = el.parentElement) {
      const style = getComputedStyle(el);
      if (el === element && (transparent(style.color) || transparent(style.webkitTextFillColor))) return null;
      if (el === hit && style.pointerEvents === 'none') hit = el.parentElement;
      const row = button && (el === button || el.hasAttribute('data-conversation-id'));
      const x = clip(style.overflowX || style.overflow);
      const y = clip(style.overflowY || style.overflow);
      if (!row && !x && !y) continue;
      const box = el.getBoundingClientRect();
      if (row || x) {
        left = Math.max(left, box.left + el.clientLeft);
        right = Math.min(right, x ? box.left + el.clientLeft + el.clientWidth : box.right);
      }
      if (row || y) {
        top = Math.max(top, box.top + el.clientTop);
        bottom = Math.min(bottom, y ? box.top + el.clientTop + el.clientHeight : box.bottom);
      }
    }
    return { left, top, right, bottom, hit };
  };
  const through = new Map();
  const visibleText = (node, button, observe = false) => {
    const range = document.createRange();
    let previous;
    let ordered = true;
    const fragment = text => {
      if (!text.data.trim()) return text.data;
      const area = textBox(text.parentElement, button);
      if (!area?.hit) return null;
      for (const { index, 0: char } of text.data.matchAll(/\S/gu)) {
        range.setStart(text, index);
        range.setEnd(text, index + char.length);
        const box = range.getBoundingClientRect();
        const inset = Math.min(0.5, box.width / 4);
        const hitLine = y => {
          if (document.elementFromPoint(box.left + inset, y) !== area.hit ||
              document.elementFromPoint(box.x + box.width / 2, y) !== area.hit) return false;
          const end = document.elementFromPoint(box.right - inset, y);
          if (end === area.hit) return true;
          if (!end || !node.contains(end) || !(text.compareDocumentPosition(end) & Node.DOCUMENT_POSITION_FOLLOWING)) return false;
          const start = end.getBoundingClientRect().left;
          return start >= box.right - 0.5 && start <= box.right + 1 &&
            document.elementFromPoint(box.right - Math.min(1.5, box.width / 3), y) === area.hit;
        };
        const upper = box.top + box.height / 4, lower = box.bottom - box.height / 4;
        if (!box.width || !box.height || box.left < area.left - 0.5 || box.right > area.right + 0.5 ||
            upper < area.top || lower > area.bottom || !button && box.bottom > area.bottom + 0.5 ||
            ![upper, box.y + box.height / 2, lower].every(hitLine)) return null;
        if (observe && area.hit !== text.parentElement) {
          const target = text.parentElement;
          if (!through.has(target)) through.set(target, []);
          through.get(target).push({ left: box.left, right: box.right, upper, lower });
        }
        if (/[\d+]/.test(char)) {
          if (previous && (box.left < previous.right - 0.5 || upper >= previous.bottom || lower <= previous.top)) ordered = false;
          previous = box;
        }
      }
      return text.data;
    };
    const readChildren = parent => {
      let content = '';
      for (const child of parent.childNodes) {
        if (child.nodeType !== 3) {
          if (!(child instanceof HTMLElement) || (!button && child.matches(controls))) continue;
          if (!visible(child)) {
            if (/[\d+]/.test(child.textContent)) return null;
            continue;
          }
        }
        const part = child.nodeType === 3 ? fragment(child) : readChildren(child);
        if (part === null) return null;
        content += part;
      }
      return content;
    };
    const value = readChildren(node);
    return ordered ? value : null;
  };
  const badgeCount = (text, full) => {
    if (!/^[1-9]\d*$/.test(full)) return null;
    const count = Number(full);
    return Number.isSafeInteger(count) && text === (count > 99 ? '99+' : full) ? count : null;
  };
  const read = button => {
    const badges = button.querySelectorAll('.ui-list-row__badge');
    if (!badges.length) return 0;
    const mark = one(badges);
    const number = mark && one(mark.querySelectorAll(':scope > [aria-hidden="true"]'));
    const text = number && visibleText(number, button, true)?.trim();
    if (!text) return null;
    const labels = mark.querySelectorAll('.ui-visually-hidden');
    if ([...mark.childNodes].some(part => part !== number && part !== labels[0] && part.textContent.trim())) return null;
    if (!labels.length) return badgeCount(text, text);
    if (labels.length !== 1 || labels[0].parentElement !== mark || labels[0] === number) return null;
    const full = labels[0].textContent.match(/^，([1-9]\d*) 条未读$/);
    return full ? badgeCount(text, full[1]) : null;
  };
  const mainCount = () => {
    const cards = root.querySelectorAll('[data-mobe-card]');
    if (!cards.length) return 0;
    const card = one(cards);
    if (card?.dataset.mobeCard !== 'true') return null;
    const badges = card.querySelectorAll('.ui-list-row__badge');
    const label = card.getAttribute('aria-label') ?? '';
    const announced = label.match(/，([1-9]\d*) 条未读$/);
    if (!badges.length) return announced ? null : 0;
    const badge = one(badges);
    if (!badge || !card.matches('button') || !announced) return null;
    return badgeCount(visibleText(badge, card, true)?.trim(), announced[1]);
  };
  const main = mainCount();
  if (main === null) return null;
  const rows = [...nav.querySelectorAll('[data-conversation-id]')];
  const byId = new Map();
  const selected = [];
  for (const row of rows) {
    const id = row.dataset.conversationId;
    if (!visible(row) && !ids.includes(id)) continue;
    if (!id?.trim() || !row.dataset.objectId?.trim() || byId.has(id) || !visible(row)) return null;
    const button = one([...row.querySelectorAll('button.ui-list-row')].filter(visible));
    if (!button) return null;
    if (button.getAttribute('aria-current') === 'true') selected.push(id);
    const count = read(button);
    if (count === null) return null;
    byId.set(id, count);
  }
  const counts = ids.map(id => byId.get(id) ?? null);
  const others = [...byId].filter(([id, n]) => !ids.includes(id) && n > 0)
    .sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0);
  const candidates = [...root.querySelectorAll('*')].filter(node =>
    node instanceof HTMLElement && !node.closest(controls) &&
    !node.contains(nav) && (node.compareDocumentPosition(nav) & Node.DOCUMENT_POSITION_FOLLOWING) &&
    visible(node) && (visibleText(node) ?? node.textContent).trim().startsWith('会话未读'));
  const labels = candidates.filter(node => !candidates.some(parent => node !== parent && parent.contains(node)));
  const label = labels.length === 1 && visibleText(labels[0], null, true)?.trim().match(/^会话未读 · ([1-9]\d*)$/);
  const total = !labels.length ? 0 : label && Number.isSafeInteger(Number(label[1])) ? Number(label[1]) : null;
  const view = { counts, total, selected, others, main };
  if (!through.size) return view;
  if (typeof IntersectionObserver !== 'function') return null;
  return new Promise(resolve => {
    const finish = result => {
      clearTimeout(timer);
      observer.disconnect();
      resolve(result);
    };
    const observer = new IntersectionObserver(entries => {
      for (const { target, isIntersecting, intersectionRect: rect } of entries) {
        const samples = through.get(target);
        if (!samples) continue;
        if (!isIntersecting || rect.width <= 0 || rect.height <= 0 || !samples.every(({ left, right, upper, lower }) =>
          left >= rect.left - 0.5 && right <= rect.right + 0.5 && upper >= rect.top && lower <= rect.bottom)) return finish(null);
        through.delete(target);
      }
      if (!through.size) finish(view);
    });
    const timer = setTimeout(() => finish(null), 1000);
    for (const target of through.keys()) observer.observe(target);
  });
}

export async function sidebarCounts(page, ids) {
  const root = bar(page);
  if (await root.count() !== 1) return null;
  return root.evaluate(sidebar, ids);
}

export function assertSidebar(view, expected, active) {
  assert.deepEqual(view?.counts, expected);
  assert.deepEqual(view.others, []);
  assert.equal(view.main, 0);
  assert.equal(view.total, expected.reduce((sum, n) => sum + n, 0));
  if (active !== undefined) assert.deepEqual(view.selected, [active]);
}

export function exactCounts(view, expected, active) {
  if (!view || !Array.isArray(view.counts) || view.counts.length !== expected.length ||
      !view.counts.every((count, i) => count === expected[i]) ||
      !Number.isSafeInteger(view.total) || !Array.isArray(view.others)) return false;
  if (active !== undefined && (view.selected.length !== 1 || view.selected[0] !== active)) return false;
  const main = view.main ?? 0;
  if (!Number.isSafeInteger(main) || main < 0) return false;
  const all = view.others.reduce((sum, [, n]) => sum + n, main + expected[0] + expected[1]);
  return all === view.total;
}

export function pairedCounts(view, expected, before, active) {
  if (!exactCounts(view, expected, active)) return false;
  if (expected[1] === 1) return before === undefined;
  return exactCounts(before, [1, 1]) && view.total === before.total - 1 &&
    (view.main ?? 0) === (before.main ?? 0) &&
    view.others.length === before.others.length && view.others.every(([id, count], i) =>
      id === before.others[i][0] && count === before.others[i][1]);
}

export async function chatTotals(session, expected, active) {
  await delay(1400);
  const backend = await unreadChats(session);
  const view = await sidebarCounts(session.page, session.fixture.data.map(row => row.conversationId));
  console.log('chat totals', { backend, visible: view?.counts, total: view?.total });
  assert.deepEqual(backend, expected);
  assertSidebar(view, expected, active);
}
