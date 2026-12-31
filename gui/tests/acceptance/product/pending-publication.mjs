/** Hold an actual pre-withdrawal response. Neither the request nor its contents are replaced. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { postCard } from './journey.mjs';
import { delay, waitFor } from '../support/home.mjs';

const recovery = 'feed.blocks.recover';

const matches = post => row => row?.conversationId === post.conversationId && row.blockId === post.blockId;

function completePage(body) {
  return body?.schemaVersion === 1 && body.method === recovery && body.ok === true && body.dispatch === 'dispatched' &&
    ['unpaired', 'complete', 'partial'].includes(body.result?.state) && Array.isArray(body.result.items) &&
    body.result.items.length === 2;
}

export function previousList(posts, params, body) {
  return Boolean(params && !['cursor', 'tag', 'conversationId', 'blockId'].some(name => name in params) &&
    completePage(body) && posts.every(post => body.result.items.filter(row =>
      matches(post)(row) && row.canUnpublish === true
    ).length === 1));
}

export function freshList([removed, kept], extra, body) {
  if (!completePage(body)) return false;
  const { items } = body.result;
  return !items.some(matches(removed)) && items.some(matches(kept)) &&
    items.find(matches(extra))?.message === extra.message;
}

async function observeFresh({ page, call, posts }) {
  const { conversationId } = posts[0];
  const message = '下一轮动态' + randomUUID().slice(0, 6);
  const { messageId: blockId } = await call('conversations.post', {
    conversationId, kind: 'recap', message, summary: message, idempotencyKey: randomUUID(),
  });
  assert.ok(blockId && !posts.some(post => post.blockId === blockId));
  const extra = { conversationId, blockId, message };
  const published = await call('feed.blocks.publish', { conversationId, blockId, published: true });
  assert.ok(matches(extra)(published) && published.published === true);
  const url = new URL('/daemon/request/' + recovery, page.url()).href;
  const card = postCard(page, extra);
  const timeout = 35000;
  await Promise.all([
    page.waitForResponse(async response => {
      if (response.url() !== url || response.status() !== 200 || response.request().method() !== 'POST') return false;
      return freshList(posts, extra, await response.json());
    }, { timeout }),
    card.getByText(message, { exact: true }).waitFor({ timeout }),
  ]);
  assert.equal(await card.count(), 1);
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

export async function whileRefreshing(session, remove, block) {
  const { page, posts, cards: [card, other] } = session;
  const url = new URL('/daemon/request/' + recovery, page.url()).href;
  const cdp = await page.context().newCDPSession(page);
  let pending;
  let error;
  let finished = false;
  let cancelled = false;
  const resume = requestId => cdp.send('Fetch.continueRequest', { requestId });
  const capture = async event => {
    const { requestId, request, responseStatusCode, networkId } = event;
    if (!pending && request.url === url && request.method === 'POST' && responseStatusCode === 200 && networkId) {
      const response = await cdp.send('Fetch.getResponseBody', { requestId });
      const body = JSON.parse(response.base64Encoded ? Buffer.from(response.body, 'base64').toString() : response.body);
      if (previousList(posts, JSON.parse(request.postData), body)) {
        pending = { requestId, networkId };
        return;
      }
    }
    await resume(requestId);
  };
  try {
    cdp.on('Network.loadingFinished', event => {
      if (event.requestId === pending?.networkId) finished = true;
    });
    cdp.on('Network.loadingFailed', event => {
      if (event.requestId === pending?.networkId) cancelled = event.canceled === true;
    });
    cdp.on('Fetch.requestPaused', event => { capture(event).catch(reason => { error = reason; }); });
    await cdp.send('Network.enable');
    await cdp.send('Fetch.enable', { patterns: [{ urlPattern: url, requestStage: 'Response' }] });
    const label = 'pre-withdrawal list with both original posts';
    try {
      await waitFor(() => pending || error, label, 23000);
    } catch (reason) {
      if (reason.message !== 'timed out waiting for ' + label) throw reason;
    }
    if (!pending || error || cancelled || finished) {
      block('recovery', 'No verified outstanding feed response before withdrawal');
      await cdp.send('Fetch.disable');
      return remove(session);
    }
    const result = await remove(session);
    const [target] = posts;
    const watcher = await page.evaluateHandle(observeRemoval, target.conversationId + '/' + target.blockId);
    try {
      if (!cancelled) await resume(pending.requestId).catch(reason => { if (!cancelled) throw reason; });
      await waitFor(() => finished || cancelled || error, 'delayed feed response completion', 5000);
      await delay(1000);
      assert.equal(await card.count(), 0);
      assert.ok(await other.isVisible());
      await observeFresh(session);
      assert.equal(await card.count(), 0);
      assert.ok(await other.isVisible());
      assert.equal(session.count('feed.blocks.publish'), 1);
      if (error) block('recovery', 'Delayed feed read interrupted');
    } finally {
      const returned = await watcher.evaluate(value => value.stop());
      await watcher.dispose();
      console.log('post-withdrawal old list', { returned, finished, cancelled });
      assert.equal(returned, false);
    }
    return result;
  } finally {
    await cdp.detach();
  }
}
