/** The isolated reader must observe the same published post before a membership change. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { launchBrowser } from '../support/browser.mjs';
import { CONNECTED_READY, waitFor } from '../support/home.mjs';
import { feedPage, inBrowser, postCard } from './journey.mjs';
import { admissionStatus, expectedRoster, verifyDenial, verifyReceipt, verifyRoster } from './paired-membership.mjs';
import { admission, history, until } from './paired-session.mjs';
import { openList } from './post-room.mjs';
import { beforeRemoval, follow, removedChat, withReaderChat } from './reader-actions.mjs';
import { readerExposure, readerReload, sameSource } from './reader-evidence.mjs';
import { operator, source } from './reader-identity.mjs';

const [writerRoot, readerRoot, conversationId, blockId, org, mode] = process.argv.slice(2);
const target = { conversationId, blockId };
const report = { mode, sent: null, before: null, removed: null, hidden: null };

async function observe(key, run) {
  try {
    await run();
    report[key] = true;
  } catch (error) {
    if (error instanceof assert.AssertionError || error.name === 'TimeoutError' ||
        error.message?.startsWith('timed out waiting for ')) report[key] = false;
  }
  return report[key] === true;
}

async function samePublication(writer, reader) {
  const [a, b] = await Promise.all([writer, reader].map(actor => source(actor, target, org)));
  if (!sameSource(a, b)) return null;
  for (const actor of [writer, reader]) {
    const rows = (await history(actor, conversationId)).filter(row => row.messageId === blockId);
    if (rows.length !== 1 || rows[0].message !== a.message || rows[0].from !== writer.from ||
        rows[0].conversationId !== conversationId || rows[0].published !== true) return null;
  }
  return a;
}

async function remove({ writer, reader, original }) {
  const view = await writer.call('conversations.get', { conversationId });
  assert.equal(view.createdBy, writer.from);
  assert.equal(view.conversationId, conversationId);
  const remaining = expectedRoster(view, reader.from);
  const receipt = await writer.call('conversations.members.remove', {
    conversationId, memberId: reader.from, idempotencyKey: randomUUID(),
  });
  verifyReceipt(receipt, conversationId, remaining);
  verifyRoster(await writer.call('conversations.get', { conversationId }), conversationId, writer.from, remaining);
  const removed = await until(async () => {
    const { items } = await reader.call('conversations.members.leave.status', { conversationId });
    assert.equal(items.length, 1);
    const [row] = items;
    assert.equal(row.joinId, original.joinId);
    if (row.phase === 'member') return false;
    assert.ok(admissionStatus(row, original, 'removed'));
    return true;
  }, result => result);
  assert.ok(removed);
}

function watchRemovedPost({ key, texts }) {
  window.removedPostExposed = false;
  const contains = node => node.getAttribute?.('data-block-key') === key ||
    Array.from(node.querySelectorAll?.('[data-block-key]') ?? []).some(card => card.dataset.blockKey === key) ||
    texts.some(text => node.textContent?.includes(text));
  const observer = new MutationObserver(changes => {
    if (changes.some(change => [...change.addedNodes, ...change.removedNodes].some(contains) ||
      (change.type === 'characterData' && (contains(change.target) || texts.some(text => change.oldValue?.includes(text)))))) {
      window.removedPostExposed = true;
      observer.disconnect();
    }
  });
  observer.observe(document, { childList: true, subtree: true, characterData: true, characterDataOldValue: true });
}

async function reopenFeed({ page, post, parent, answer, link }, absent) {
  const origin = new URL(page.url()).origin;
  const tracker = readerExposure(post, [parent, answer]);
  let pending = 0;
  let incomplete = false;
  let opened = false;
  let latestList;
  let state = null;
  function observe(request) {
    const url = new URL(request.url());
    const method = url.pathname.split('/').at(-1);
    if (url.origin !== origin || request.method() !== 'POST' || request.frame() !== page.mainFrame() ||
        (!method.startsWith('feed.blocks.') && method !== 'conversations.history')) return;
    const params = request.postDataJSON();
    if (opened && ['feed.blocks.list', 'feed.blocks.recover'].includes(method) &&
        !params?.conversationId && !params?.blockId && !params?.cursor && !params?.tag && (!params?.list || params.list === 'all')) {
      latestList = request;
      state = null;
    }
    pending++;
    request.response().then(async response => {
      if (!response) {
        incomplete = true;
        return;
      }
      const body = await response.json();
      tracker.observe(method, params, body);
      if (request === latestList) state = readerReload(conversationId, org, {
        method, main: true, params, status: response.status(), body,
      });
    }).catch(() => { incomplete = true; }).finally(() => { pending--; });
  }
  async function clear() {
    assert.equal(tracker.exposed(), false);
    assert.equal(await page.evaluate(() => window.removedPostExposed), false);
  }
  await page.addInitScript(watchRemovedPost, { key: conversationId + '/' + blockId, texts: [post.message, parent, answer] });
  page.on('request', observe);
  try {
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.locator(CONNECTED_READY).waitFor();
    opened = true;
    await openList(page);
    const feed = feedPage(page);
    await feed.waitFor();
    const confirmed = async () => {
      await clear();
      if (pending || !state) return false;
      const request = latestList;
      const content = state === 'list' ? feed.locator('.feed-list')
        : state === 'local' ? feed.getByRole('status').getByText('当前仅显示本机动态。', { exact: true })
          : feed.getByText(/^(暂无动态|还没有动态。)$/);
      return await content.isVisible() && request === latestList && !pending && Boolean(state);
    };
    await waitFor(confirmed, 'a matching complete feed or local-only view after removal');
    await absent();
    if (mode === 'link') await follow(page, post, link, false);
    await absent();
    await waitFor(confirmed, 'the latest complete feed after checking the removed post');
    await clear();
    if (incomplete) throw new Error('Unconfirmed response after removal');
  } finally {
    page.off('request', observe);
    assert.equal(tracker.exposed(), false);
  }
}

async function hidden(lab) {
  const { writer, reader, post, page, parent, answer } = lab;
  const refused = request => verifyDenial(request, conversationId, 'removed');
  await refused(() => history(reader, conversationId));
  await refused(() => reader.call('feed.blocks.get', target));
  if (lab.chat) await refused(() => reader.call('feed.blocks.replies.list', target));
  await refused(() => reader.call('feed.blocks.ref.resolve', { ref: post.ref }));
  const stale = 'stale-' + randomUUID();
  await refused(() => reader.call('conversations.post', {
    conversationId, feedBlockId: blockId, replyTo: blockId, message: stale, summary: stale, idempotencyKey: randomUUID(),
  }));
  const own = await history(writer, conversationId);
  assert.ok(own.some(row => row.messageId === blockId && row.message === post.message && row.published === true));
  assert.ok(!own.some(row => row.message === stale));
  let groupState;
  if (lab.chat) {
    groupState = await removedChat(lab, own);
    await page.bringToFront();
  }
  if (mode === 'comment' || mode === 'retry') assert.ok(!own.some(row => row.message === answer));
  for (const params of [{}, { org }]) {
    const list = await reader.call('feed.blocks.list', { ...params, list: 'all', limit: 50 });
    assert.ok(!list.nextCursor);
    assert.ok(!list.items.some(row => row.conversationId === conversationId && row.blockId === blockId));
  }
  const absent = async () => {
    await postCard(page, post).waitFor({ state: 'detached' });
    const text = await page.locator('body').innerText();
    for (const value of [post.message, parent, answer]) assert.ok(!text.includes(value));
  };
  await absent();
  await reopenFeed(lab, absent);
  if (lab.chat && !groupState) throw new Error('Original group entry or read result unconfirmed after reload');
}

async function exercise(writer, reader, post, original, authorPage, page, chat) {
  const lab = { chat, writer, reader, post, original, page, authorPage, mode, admissionId: original.joinId,
    parent: 'question-' + randomUUID(), answer: 'answer-' + randomUUID(),
    replySent: () => { report.sent = true; } };
  if (!await observe('before', () => beforeRemoval(lab))) {
    if (mode === 'reply' && report.sent !== true) {
      report.sent = report.before;
      report.before = null;
    }
    return;
  }
  if (!sameSource(post, await samePublication(writer, reader))) return;
  if (!await observe('removed', () => remove(lab))) return;
  await observe('hidden', () => hidden(lab));
}

async function run() {
  const [writer, reader] = await Promise.all([writerRoot, readerRoot].map(operator));
  if (writer.from === reader.from) return;
  const post = await samePublication(writer, reader);
  if (!post) return;
  const original = await admission(reader, org, conversationId);
  if (!original.joinId) return;
  const browser = await launchBrowser();
  try {
    await inBrowser({ ...writer, browser, visit: ({ page: authorPage }) =>
      inBrowser({ ...reader, browser, visit: ({ page }) => {
        const runWith = chat => exercise(writer, reader, post, original, authorPage, page, chat);
        if (!['locate', 'reply'].includes(mode)) return runWith();
        return withReaderChat(page, runWith);
      } }) });
  } finally {
    await browser.close();
  }
}

try {
  await run();
} catch (error) {
  console.error('reader prerequisite', error.name);
}
console.log(JSON.stringify(report));
