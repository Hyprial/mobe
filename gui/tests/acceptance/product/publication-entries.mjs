import assert from 'node:assert/strict';
import { isDeepStrictEqual } from 'node:util';
import { recentConversation } from '../support/browser.mjs';
import { delay, waitFor } from '../support/home.mjs';
import { button, feedPage, postCard } from './journey.mjs';
import { item, method, select } from './publication.mjs';
import { feedButton } from './unread-state.mjs';
import { observeClick } from './reader-evidence.mjs';

export function confirmsPublication(original, params, body) {
  const published = data => data?.conversationId === original.conversationId &&
    data.blockId === original.blockId && data.published === true;
  const receipt = body?.result;
  return body?.ok === true && published(params) && published(receipt) &&
    receipt.publishedBy?.kind === 'user' && receipt.publishedBy.id === original.user &&
    Number.isSafeInteger(receipt.publishedAtMs);
}

function samePost(post, original) {
  return post?.conversationId === original.conversationId && post.blockId === original.blockId &&
    post.author?.kind === 'user' && post.author.id === original.user &&
    post.publishedBy?.kind === 'user' && post.publishedBy.id === original.user &&
    post.message === original.message && isDeepStrictEqual(post.tags, original.tags);
}

function ordinaryFirstPage(params) {
  return params && typeof params === 'object' && !Array.isArray(params) &&
    (params.list === undefined || params.list === 'all') &&
    params.cursor === undefined && params.tag === undefined && params.conversationId === undefined;
}

function firstPages(reads, renderedAt = Infinity) {
  const pages = new Set();
  const pending = new Set();
  let scope;
  let root;
  let terminal;
  let recovery;
  for (const read of reads) {
    if (!read || !['feed.blocks.list', 'feed.blocks.recover'].includes(read.method)) continue;
    const { params } = read;
    if (!ordinaryFirstPage(params) || params.blockId !== undefined) continue;
    if (!scope && params.ticket === undefined) {
      scope = params;
      root = read;
    }
    if (!scope || params.org !== scope.org || params.limit !== scope.limit) continue;
    if (read.method === 'feed.blocks.list') {
      if (params.ticket === undefined) pages.add(read);
      if (root === read) terminal = read;
      continue;
    }
    const result = read.body?.result;
    if (params.ticket !== undefined) {
      if (!pending.has(params.ticket)) continue;
      if (result?.ticket !== params.ticket) return { invalid: true };
      pending.delete(params.ticket);
    }
    if (result?.state === 'syncing') {
      if (typeof result.ticket !== 'string' || !result.ticket.trim()) return { invalid: true };
      pending.add(result.ticket);
    } else {
      pages.add(read);
      if (root === read || (params.ticket !== undefined && params.ticket === root.body?.result?.ticket)) {
        terminal ??= read;
      }
      if (read.completedAt === undefined || (read.completedAt <= renderedAt &&
          (!recovery || read.completedAt > recovery.completedAt))) recovery = read;
    }
  }
  return { pages, state: recovery?.body?.result?.state, terminal, waiting: pending.size > 0 };
}

function matchesRecovery(state, notices) {
  return state !== 'syncing' && notices.local === (state === 'unpaired') && notices.partial === (state === 'partial');
}

export function confirmsEntry(original, route, reads, notices) {
  if (!original?.user || !original.blockId || !original.conversationId || notices.missing) return false;
  const ordinary = firstPages(reads, notices.renderedAt);
  if (ordinary.invalid || ordinary.waiting || notices.syncing) return false;
  let listed = false;
  let opened = false;
  let state = ordinary.state;
  for (const read of reads) {
    if (read?.status !== 200 || read.body?.ok !== true) return false;
    const { method, params, body: { result } } = read;
    const direct = method === 'feed.blocks.get' || params?.blockId !== undefined;
    if (direct && (params?.conversationId !== original.conversationId || params.blockId !== original.blockId)) return false;
    if (method === 'feed.blocks.get') {
      if (!samePost(result?.item, original)) return false;
      opened = true;
      continue;
    }
    if (!['feed.blocks.list', 'feed.blocks.recover'].includes(method) || !Array.isArray(result?.items)) return false;
    if (method === 'feed.blocks.recover') {
      if (route !== 'list' && direct && ordinary.state === undefined) state = result.state;
      if (result.state === 'syncing') continue;
      if (!['complete', 'partial', 'unpaired'].includes(result.state)) return false;
    }
    if (!direct && !ordinary.pages.has(read)) continue;
    const matches = result.items.filter(row => row?.conversationId === original.conversationId && row.blockId === original.blockId);
    if (matches.length > 1 || (matches.length && !samePost(matches[0], original))) return false;
    if (direct) {
      if (matches.length !== 1) return false;
      opened = true;
    } else if (route === 'list') {
      if (matches.length !== 1) return false;
      listed = true;
    } else {
      listed = matches.length === 1;
    }
  }
  if (!matchesRecovery(state, notices)) return false;
  return listed || (route !== 'list' && opened);
}

export async function backToPost(page, ref) {
  await select(page, ref.conversationId);
  await feedPage(page).waitFor({ state: 'hidden' });
  await item(page, ref.blockId).waitFor();
  assert.equal(await recentConversation(page, ref.conversationId).getAttribute('aria-current'), 'true');
}

function firstRender(reads, frames) {
  const { terminal } = firstPages(reads);
  if (!terminal || !reads.every(read => Number.isFinite(read?.completedAt))) return false;
  const frame = frames.find(frame => frame.at >= terminal.completedAt);
  const state = terminal.method === 'feed.blocks.recover' ? terminal.body?.result?.state : undefined;
  if (!frame?.matched || !matchesRecovery(state, frame)) return false;
  return reads.every(read => read === terminal ||
    read.completedAt < terminal.completedAt || read.completedAt > frame.at);
}

function watchEntry(button, ref) {
  const result = { seen: false, frames: [] };
  const visible = el => el.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  const shown = (scope, selector) => Array.from(scope.querySelectorAll(selector)).filter(visible);
  let previous = [];
  const sample = (record) => {
    if (record && shown(document, '.toast-host .toast').some(el =>
      el.innerText.includes('原动态已不存在或你无权查看'))) result.seen = true;
    if (!ref) return;
    const feed = shown(document, '[data-page="feed"]')[0];
    if (!feed || shown(feed, ':scope > [aria-busy="true"].ui-state').length) {
      previous = [];
      return;
    }
    const hints = shown(feed, '.feed-notice__text').map(el => el.innerText);
    const local = hints.includes('当前仅显示本机动态。');
    const partial = hints.includes('部分动态尚未同步');
    const lists = shown(feed, ':scope > .feed-list');
    const empty = shown(feed, ':scope > .ui-state--neutral');
    if (hints.includes('正在同步动态…') || !(lists.length || empty.length || local || partial)) {
      previous = [];
      return;
    }
    const shell = feed.closest('.ui-shell-page');
    const title = shell?.querySelector('h1')?.innerText;
    const filtered = !shell || shown(shell, '.feed-header__subtitle').length > 0 ||
      shown(shell, '.feed-header__actions button').some(el => el.innerText === '退出筛选');
    const pinned = shown(feed, '.feed-card--target').length > 0;
    const cards = lists.flatMap(list => shown(list, '[data-block-key]'));
    const view = [feed, title, filtered, pinned, local, partial, lists.length, ...lists, empty.length, ...empty];
    for (const card of cards) view.push(card, card.dataset.blockKey, card.dataset.conversationId, card.dataset.blockId);
    if (view.length === previous.length && view.every((value, index) => value === previous[index])) return;
    previous = view;
    if (!record) return;
    const matching = cards.filter(el => el.dataset.blockKey === ref.conversationId + '/' + ref.blockId);
    const matched = title === '动态' && !filtered && !pinned && lists.length === 1 && !empty.length &&
      matching.length === 1 && matching[0].dataset.conversationId === ref.conversationId &&
      matching[0].dataset.blockId === ref.blockId;
    result.frames.push({ at: performance.timeOrigin + performance.now(), matched, local, partial });
  };
  const observer = new MutationObserver(() => sample(true));
  const start = () => {
    sample(false);
    observer.observe(document.body, { attributes: true, childList: true, characterData: true, subtree: true });
  };
  button.addEventListener('click', start, { capture: true, once: true });
  return { result, stop: () => { button.removeEventListener('click', start, true); observer.disconnect(); } };
}

export async function viewPublication(session, original, route, { writes = 1, code = 'F24.01', beforeOpen } = {}) {
  const { page, count } = session;
  if (route !== 'immediate') await backToPost(page, original);
  if (beforeOpen) await beforeOpen();
  const toast = page.locator('.toast-host .toast').filter({ has: page.getByText('已发布到动态', { exact: true }) });
  const control = route === 'immediate' ? button(toast, '立即查看')
    : route === 'list' ? feedButton(page) : button(item(page, original.blockId), '查看动态');
  const reads = [];
  const warning = await control.evaluateHandle(watchEntry, route === 'list'
    ? { conversationId: original.conversationId, blockId: original.blockId } : null);
  const origin = new URL(page.url()).origin;
  let started = false;
  const record = request => {
    if (!started || request.method() !== 'POST' || request.frame() !== page.mainFrame()) return;
    const url = new URL(request.url());
    const method = url.pathname.split('/').at(-1);
    if (url.origin !== origin || !['feed.blocks.get', 'feed.blocks.list', 'feed.blocks.recover'].includes(method)) return;
    const index = reads.push(null) - 1;
    request.response().then(async response => {
      if (!response) return;
      const body = await response.json();
      const { startTime, responseEnd } = request.timing();
      const completedAt = startTime > 0 && responseEnd >= 0 ? startTime + responseEnd : null;
      reads[index] = { method, params: request.postDataJSON(), status: response.status(), body, completedAt };
    }).catch(() => {});
  };
  page.on('request', record);
  try {
    await observeClick(page, control, () => { started = true; });
    const card = postCard(page, original);
    const target = feedPage(page).locator('.feed-card--target');
    if (route !== 'list') await card.and(target).first().waitFor();
    await card.first().waitFor();
    assert.equal(await target.count(), route === 'list' ? 0 : 1);
    const visible = text => feedPage(page).getByText(text, { exact: true }).filter({ visible: true }).count();
    const settled = async () => {
      if (!reads.length || !reads.every(Boolean)) return false;
      const first = firstPages(reads);
      if (first.invalid) return true;
      if (first.waiting || (route === 'list' && !first.pages.size)) return false;
      return await visible('正在同步动态…') === 0;
    };
    await waitFor(settled, 'publication recovery completed', 10000);
    await delay(1100);
    await waitFor(settled, 'late publication recovery completed', 5000);
    let renderedAt;
    if (route === 'list') {
      const frames = await warning.evaluate(({ result }) => result.frames);
      assert.ok(firstRender(reads, frames), 'ordinary first render must show the original post and its recovery status');
      renderedAt = frames.at(-1).at;
    }
    assert.equal(await card.count(), 1);
    assert.ok(await card.isVisible());
    assert.equal(await card.getAttribute('data-conversation-id'), original.conversationId);
    assert.equal(await card.getAttribute('data-block-id'), original.blockId);
    const source = card.locator('.feed-card__source-btn, .feed-card__source-text');
    assert.equal(await source.count(), 1);
    assert.ok(await source.isVisible());
    assert.equal(await source.innerText(), original.title);
    const author = card.locator('.feed-card__publisher');
    assert.equal(await author.count(), 1);
    assert.ok(await author.isVisible());
    assert.equal(await author.innerText(), original.publisher);
    const summary = card.locator('.feed-card__summary');
    assert.equal(await summary.count(), 1);
    assert.ok(await summary.isVisible());
    assert.equal(await summary.evaluate(el => el.firstChild.textContent), original.message);
    assert.deepEqual(await summary.locator('.feed-card__tag:visible').allTextContents(), original.tags.map(tag => '#' + tag));
    const notices = {
      renderedAt,
      syncing: await visible('正在同步动态…') > 0,
      missing: await warning.evaluate(({ result }) => result.seen) ||
        await page.getByText('原动态已不存在或你无权查看。', { exact: true }).filter({ visible: true }).count() > 0,
      local: await visible('当前仅显示本机动态。') > 0,
      partial: await visible('部分动态尚未同步') > 0,
    };
    assert.ok(confirmsEntry(original, route, reads, notices));
    assert.equal(count(method), writes);
    console.log(code, 'verified entry', route, 'reads', reads.length, 'local', notices.local, 'partial', notices.partial);
    return reads;
  } finally {
    page.off('request', record);
    const unsuccessful = reads.filter(read => read?.status !== 200 || read.body?.ok !== true);
    if (unsuccessful.length) console.log(code, 'unsuccessful reads', route, unsuccessful.length);
    await warning.evaluate(({ stop }) => stop());
    await warning.dispose();
  }
}
