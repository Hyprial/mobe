/**
 * #3114 F26.03, #3202. Losing browser connectivity before dispatch and losing a
 * committed response need different retry decisions. The second click
 * below is a negative test in a disposable group, only if the original
 * text is still offered for submission after a verified delivery.
 * KP-507 prevents establishing the same visible post before a member
 * loses permission. Withdrawing a post is a separate scenario.
 */
import assert from 'node:assert/strict';
import { sharedPost } from './shared-post.mjs';
import { chatPage } from '../support/browser.mjs';
import { delay, waitFor } from '../support/home.mjs';
import { close, history, input, open, posted, send, submit } from './feed-comments.mjs';
import { productFeed } from './feed-session.mjs';

const method = 'conversations.post';
const question = '这次周报在几号完成？';
const text = '本周五交付';
const deliveries = session => session.proxy.posts.filter(entry => entry.method === method);
const comments = card => card.locator('.feed-reply');
const quote = card => card.getByRole('button', { name: '取消回复', exact: true });

async function prepare(session) {
  const { call, cards: [card], posts: [{ conversationId, blockId }] } = session;
  const { messageId } = await call(method, {
    conversationId, replyTo: blockId, feedBlockId: blockId, message: question, summary: question,
    idempotencyKey: 'feed-retry-reference-comment',
  });
  await open(card);
  const comment = comments(card).filter({ hasText: question });
  await comment.getByRole('button', { name: '回复', exact: true }).click();
  await input(card).fill(text);
  await quote(card).waitFor();
  return messageId;
}

async function retained(card) {
  assert.equal(await input(card).inputValue(), text);
  assert.ok(await quote(card).isVisible());
}

async function checkPost(session, parent) {
  const requests = deliveries(session);
  assert.equal(requests.length, 1);
  const { conversationId, blockId } = session.posts[0];
  assert.equal(requests[0].params.conversationId, conversationId);
  assert.equal(requests[0].params.feedBlockId, blockId);
  assert.equal(requests[0].params.replyTo, parent);
  assert.equal(requests[0].params.message, text);
  assert.ok(requests[0].params.idempotencyKey);
  return posted(session, text, parent);
}

async function offline(session, check) {
  const { page, cards: [card] } = session;
  const parent = await prepare(session);
  const before = await history(session);
  return check('action', async () => {
    await page.context().setOffline(true);
    try {
      await Promise.all([
        page.waitForEvent('requestfailed', request => request.url().endsWith('/' + method)),
        send(card).click(),
      ]);
      await card.locator('.feed-composer__notice').waitFor();
      assert.equal(deliveries(session).length, 0);
      assert.deepEqual(await history(session), before);
      await close(card);
      await open(card);
      await retained(card);
    } finally {
      await page.context().setOffline(false);
    }
    await close(card);
    await open(card);
    await comments(card).filter({ hasText: question }).waitFor();
    await retained(card);
    assert.deepEqual(await history(session), before);
    assert.equal(deliveries(session).length, 0);
    await submit(card, text);
    await close(card);
    await open(card);
    await comments(card).filter({ hasText: text }).waitFor();
    assert.equal(await input(card).inputValue(), '');
    assert.equal(await quote(card).count(), 0);
    await checkPost(session, parent);
    assert.equal((await history(session)).length, before.length + 1);
    console.log('offline writes=0, automatic writes=0, manual writes=1, parent matched, draft cleared');
  });
}

async function lostResponse(session) {
  const { page, cards: [card], proxy } = session;
  const parent = await prepare(session);
  await send(card).click();
  await waitFor(() => proxy.dropped.length === 1, 'committed reply response dropped', 8000);
  const id = await checkPost(session, parent);
  const { request, response } = proxy.dropped[0];
  assert.equal(response.result.messageId, id);
  assert.equal(response.result.operationId, request.params.idempotencyKey);
  assert.equal(response.result.deliveries[0].accepted, true);
  await waitFor(async () => !(await input(card).isDisabled()), 'post attempt settled', 8000);
  await card.getByRole('button', { name: /^在对话中查看/ }).click();
  await chatPage(page).locator('li[data-message-id="' + id + '"]').getByText(text, { exact: true }).waitFor();
  await page.locator('.app-sidebar').getByRole('button', { name: /^动态/ }).click();
  await open(card);
  await comments(card).filter({ hasText: text }).waitFor();
  assert.equal(await checkPost(session, parent), id);
  return { id, parent };
}

async function sameKey(session) {
  const { id, parent } = await lostResponse(session);
  const { conversationId, feedBlockId, replyTo, message, summary, idempotencyKey } = deliveries(session)[0].params;
  const result = await session.call(method, { conversationId, feedBlockId, replyTo, message, summary, idempotencyKey });
  assert.equal(result.operationId, idempotencyKey);
  assert.equal(result.messageId, id);
  assert.equal(result.deliveries[0].duplicate, true);
  assert.equal(await checkPost(session, parent), id);
  console.log('same-key control: duplicate=true, original id, one stored reply');
}

async function verifyLost(session) {
  const { cards: [card], posts: [post] } = session;
  const { id, parent } = await lostResponse(session);
  const started = performance.now();
  await delay(5000);
  assert.equal(await checkPost(session, parent), id);
  const value = await input(card).inputValue();
  const quoted = await quote(card).isVisible();
  const canResubmit = value === text && await send(card).isEnabled();
  console.log('verified in chat and thread after response loss', {
    observedMs: Math.round(performance.now() - started),
    retainedText: value === text, quoted, canResubmit, writes: deliveries(session).length,
  });
  if (canResubmit) {
    await send(card).click();
    await waitFor(async () => !(await input(card).isDisabled()),
      'unchanged draft handled', 6000);
    await close(card);
    await open(card);
    await card.locator('.feed-reply__text').filter({ hasText: text }).first().waitFor();
  }
  const writes = deliveries(session);
  const rows = (await history(session)).filter(row => row.message === text);
  const { replies } = await session.call('feed.blocks.replies.list', post);
  const inFeed = replies.filter(row => row.message === text);
  const visible = await card.locator('.feed-reply__text').filter({ hasText: text }).count();
  assert.ok(writes.every(({ params }) => params.conversationId === post.conversationId &&
    params.feedBlockId === post.blockId && params.replyTo === parent && params.message === text && params.idempotencyKey));
  assert.ok(rows.every(row => row.replyTo?.messageId === parent));
  const ids = items => items.map(row => row.messageId).sort();
  console.log('readback', {
    clickedAgain: canResubmit, writes: writes.length,
    keys: new Set(writes.map(row => row.params.idempotencyKey)).size,
    ids: new Set(ids(rows)).size, stored: rows.length, inFeed: inFeed.length, visible,
  });
  assert.deepEqual(ids(inFeed), ids(rows));
  assert.equal(visible, rows.length);
  assert.deepEqual(ids(rows), [id], 'a confirmed draft cannot create a second message');
  assert.equal(value, '', 'the already delivered draft must be cleared');
  assert.equal(quoted, false);
}

await productFeed('F26.03', async (visit, check) => {
  const ready = await visit({ dropMethod: null }, session => offline(session, check));
  if (ready) await check('outcome', async () => {
    await visit({ dropMethod: method }, sameKey);
    await visit({ dropMethod: method }, verifyLost);
  });
  const peer = await sharedPost();
  if (!peer.restored) {
    console.log('recovery BLOCKED before access change', peer.stage);
    return;
  }
  if (!peer.denied || !peer.writeDenied) {
    await check('recovery', async () => assert.fail('removed member still has read or write access'));
  } else {
    console.log('removed member denied, separate speak-only restriction and draft UI still require a fixture');
  }
});
