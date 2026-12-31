/**
 * Hold an unmodified pre-withdrawal response. For a completed read, Chrome's loadingFinished
 * timestamp can predate the pause. Compare responseReceived to the trusted confirmation
 * on the same CDP clock and require completion of that same request.
 */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { isDeepStrictEqual } from 'node:util';
import { from, postCard } from './journey.mjs';
import { delay, waitFor } from '../support/home.mjs';

const recovery = 'feed.blocks.recover';

const matches = post => row => row?.conversationId === post.conversationId && row.blockId === post.blockId;

function completePage(body) {
  return body?.schemaVersion === 1 && body.method === recovery && body.ok === true && body.dispatch === 'dispatched' &&
    ['unpaired', 'complete', 'partial'].includes(body.result?.state) && Array.isArray(body.result.items) &&
    body.result.items.length === 2;
}

function exact(row, post) {
  const owner = value => value?.kind === 'user' && value.id === post.author.id;
  return matches(post)(row) && row.conversationKind === 'group' && row.conversationTitle === post.conversationTitle &&
    row.org === post.org && row.canUnpublish === true && !!row.ref && (!post.ref || row.ref === post.ref) &&
    row.message === post.message && isDeepStrictEqual(row.tags, post.tags) &&
    owner(row.author) && owner(row.publishedBy) && row.author.displayName === post.author.displayName;
}

function allInScope(params, original) {
  return params && !Array.isArray(params) && typeof params === 'object' &&
    params.org === (original.org ?? undefined) && (params.list === undefined || params.list === 'all') &&
    !['cursor', 'tag', 'conversationId', 'blockId'].some(name => name in params);
}

export function previousList(posts, params, body) {
  return Boolean(posts.length === 2 && !matches(posts[0])(posts[1]) && allInScope(params, posts[0]) &&
    completePage(body) && posts.every(post => body.result.items.filter(row => exact(row, post)).length === 1));
}

export function freshList([removed, kept], extra, body, params = {}) {
  if (!allInScope(params, kept) || !completePage(body)) return false;
  const { items } = body.result;
  return !items.some(matches(removed)) && items.some(row => exact(row, kept)) &&
    items.some(row => exact(row, extra) && row.ref !== removed.ref && row.ref !== kept.ref);
}

async function originals({ call, posts }) {
  const snapshots = [];
  for (const [i, ref] of posts.entries()) {
    const { item } = await call('feed.blocks.get', ref);
    assert.equal(item.author.id, from);
    assert.equal(item.publishedBy.id, from);
    assert.ok(matches(ref)(item) && item.ref && item.message && item.canUnpublish);
    assert.deepEqual(item.tags, [i ? '设计' : '进度']);
    if (i) assert.equal(item.org, snapshots[0].org);
    snapshots.push(item);
  }
  return snapshots;
}

async function checkCard(card, post) {
  const summary = card.locator('.feed-card__summary');
  assert.ok(await summary.isVisible());
  assert.equal(await summary.evaluate(el => el.firstChild?.textContent), post.message);
  assert.deepEqual(await summary.locator('.feed-card__tag:visible').allTextContents(), post.tags.map(tag => '#' + tag));
}

async function observeFresh({ page, call }, posts) {
  const { conversationId, conversationTitle, author, org } = posts[0];
  const message = '下一轮动态' + randomUUID().slice(0, 6);
  const { messageId: blockId } = await call('conversations.post', {
    conversationId, kind: 'recap', message, summary: message, idempotencyKey: randomUUID(),
  });
  assert.ok(blockId && !posts.some(post => post.blockId === blockId));
  const extra = { conversationId, blockId, message, conversationTitle, author, org, tags: [] };
  const url = new URL('/daemon/request/' + recovery, page.url()).href;
  const card = postCard(page, extra);
  const timeout = 35000;
  const [, published] = await Promise.all([
    page.waitForResponse(async response => {
      if (response.url() !== url || response.status() !== 200 || response.request().method() !== 'POST') return false;
      return freshList(posts, extra, await response.json(), response.request().postDataJSON());
    }, { timeout }),
    call('feed.blocks.publish', { conversationId, blockId, published: true }),
    card.getByText(message, { exact: true }).waitFor({ timeout }),
  ]);
  assert.ok(matches(extra)(published) && published.published === true && published.publishedBy?.id === author.id);
  assert.equal(await card.count(), 1);
  await checkCard(card, extra);
  console.log('next independent publication visible without navigation');
}

export function observeRemoval(key) {
  const matches = el => el.dataset?.blockKey === key;
  const contains = node => matches(node) || Array.from(node.querySelectorAll?.('[data-block-key]') ?? []).some(matches);
  let returned = contains(document);
  const monitor = records => {
    returned ||= records.some(record => record.oldValue === key || matches(record.target) ||
      Array.from(record.addedNodes).some(contains));
  };
  const observer = new MutationObserver(monitor);
  observer.observe(document.body, { subtree: true, childList: true, attributeOldValue: true, attributeFilter: ['data-block-key'] });
  return {
    stop() {
      monitor(observer.takeRecords());
      observer.disconnect();
      return returned;
    },
  };
}

export function crossesConfirmation(clicks, end) {
  const [at] = clicks;
  const delivered = end?.kind === 'finished' ? end.received : end?.kind === 'cancelled' ? end.at : null;
  return clicks.length === 1 && Number.isFinite(at) && at > 0 && Number.isFinite(delivered) && delivered > at;
}

export async function whileRefreshing(session, remove, block) {
  const { page, cards: [card, other] } = session;
  const posts = await originals(session);
  const url = new URL('/daemon/request/' + recovery, page.url()).href;
  const cdp = await page.context().newCDPSession(page);
  let pending;
  let inspecting;
  let error;
  const marker = 'withdraw-' + randomUUID();
  const clicks = [];
  let end;
  const complete = (event, kind) => {
    if (event.requestId === inspecting?.networkId) inspecting.ended = true;
    if (event.requestId === pending?.networkId) end ??= { kind, at: event.timestamp, received: pending.received };
  };
  const arm = control => control.evaluate((button, marker) => {
    button.addEventListener('click', event => {
      if (event.isTrusted) console.timeStamp(marker);
    }, { once: true, capture: true });
  }, marker);
  const resume = requestId => cdp.send('Fetch.continueRequest', { requestId });
  const capture = async event => {
    const { requestId, request, responseStatusCode, networkId } = event;
    if (!pending && !inspecting && request.url === url && request.method === 'POST' && responseStatusCode === 200 && networkId) {
      inspecting = { requestId, networkId };
      try {
        const response = await cdp.send('Fetch.getResponseBody', { requestId });
        const body = JSON.parse(response.base64Encoded ? Buffer.from(response.body, 'base64').toString() : response.body);
        if (!inspecting.ended && previousList(posts, JSON.parse(request.postData), body)) {
          pending = inspecting;
          return;
        }
      } finally {
        inspecting = undefined;
      }
    }
    await resume(requestId);
  };
  try {
    cdp.on('Network.responseReceived', ({ requestId, response, timestamp }) => {
      if (requestId === pending?.networkId && response.url === url && response.status === 200) {
        pending.received ??= timestamp;
      }
    });
    cdp.on('Network.loadingFinished', event => complete(event, 'finished'));
    cdp.on('Network.loadingFailed', event => complete(event, event.canceled === true ? 'cancelled' : 'failed'));
    cdp.on('Performance.metrics', ({ title, metrics }) => {
      if (title === marker) clicks.push(metrics.find(item => item.name === 'Timestamp')?.value);
    });
    await cdp.send('Performance.enable');
    cdp.on('Fetch.requestPaused', event => { capture(event).catch(reason => { error = reason; }); });
    await cdp.send('Network.enable');
    await cdp.send('Fetch.enable', { patterns: [{ urlPattern: url, requestStage: 'Response' }] });
    const label = 'pre-withdrawal list with both original posts';
    try {
      await waitFor(() => pending || error, label, 23000);
    } catch (reason) {
      if (reason.message !== 'timed out waiting for ' + label) throw reason;
    }
    if (!pending || error || end) {
      block('recovery', 'No verified outstanding feed response before withdrawal');
      await cdp.send('Fetch.disable');
      return { withdrawal: await remove(session), observed: false };
    }
    const result = await remove(session, arm);
    const [target] = posts;
    const watcher = await page.evaluateHandle(observeRemoval, target.conversationId + '/' + target.blockId);
    try {
      if (!end) await resume(pending.requestId).catch(reason => { if (!end) error = reason; });
      const label = 'delayed feed response completion';
      try {
        await waitFor(() => end || error, label, 5000);
      } catch (reason) {
        if (reason.message !== 'timed out waiting for ' + label) throw reason;
        error = reason;
      }
      await delay(1000);
      assert.equal(await card.count(), 0);
      assert.ok(await other.isVisible());
      await checkCard(other, posts[1]);
      await observeFresh(session, posts);
      assert.equal(await card.count(), 0);
      assert.ok(await other.isVisible());
      await checkCard(other, posts[1]);
      assert.equal(session.count('feed.blocks.publish'), 1);
      if (error) block('recovery', 'Delayed feed read interrupted');
    } finally {
      const returned = await watcher.evaluate(value => value.stop());
      await watcher.dispose();
      console.log('post-withdrawal old list', { returned, end: end?.kind, crossed: crossesConfirmation(clicks, end) });
      assert.equal(returned, false);
    }
    return { withdrawal: result, observed: !error && crossesConfirmation(clicks, end) };
  } finally {
    await cdp.detach();
  }
}
