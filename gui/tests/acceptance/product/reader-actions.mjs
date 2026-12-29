/** Use the writer's posted data or copied reference as the only input to the reader. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { chatPage } from '../support/browser.mjs';
import { delay, waitFor } from '../support/home.mjs';
import { input, open, send, submit } from './feed-comments.mjs';
import { bar, button, postCard } from './journey.mjs';
import { admission, history } from './paired-session.mjs';
import { refusedAs } from './paired-membership.mjs';
import { openList, quoted, replies } from './post-room.mjs';
import { item, select } from './publication.mjs';

async function share(page, post) {
  const origin = new URL(page.url()).origin;
  const card = postCard(page, post);
  await page.bringToFront();
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write'], { origin });
  await button(card, /^分享/).click();
  await delay(400);
  const dialog = page.getByRole('dialog');
  if (await dialog.isVisible()) await button(dialog, '复制链接').click();
  const link = await page.evaluate(() => navigator.clipboard.readText());
  assert.equal(link, post.ref);
  return link;
}

export async function follow(page, post, link, allowed) {
  await page.bringToFront();
  await button(bar(page), '搜索').click();
  const search = page.getByRole('searchbox', { name: '搜索对话', exact: true });
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url().endsWith('/feed.blocks.ref.resolve') && r.request().postDataJSON()?.ref === link),
    search.evaluate((field, ref) => {
      const clipboardData = new DataTransfer();
      clipboardData.setData('text/plain', ref);
      field.dispatchEvent(new ClipboardEvent('paste', { clipboardData, bubbles: true, cancelable: true }));
    }, link),
  ]);
  const body = await response.json();
  assert.equal(body.ok, allowed);
  const card = postCard(page, post);
  if (allowed) {
    assert.equal(body.result.conversationId, post.conversationId);
    assert.equal(body.result.blockId, post.blockId);
    await card.and(page.locator('.feed-card--target')).waitFor();
    assert.ok((await card.innerText()).includes(post.message));
  } else {
    assert.ok(refusedAs(body.error, post.conversationId, 'removed'));
    assert.ok(!(await page.locator('body').innerText()).includes(post.message));
    await page.keyboard.press('Escape');
    assert.equal(await card.count(), 0);
  }
}

async function replyToWriter(lab, card) {
  const { writer, reader, post, parent, answer, authorPage, mode } = lab;
  const { conversationId, blockId } = post;
  const { messageId } = await writer.call('conversations.post', {
    conversationId, feedBlockId: blockId, replyTo: blockId, message: parent, summary: parent,
    idempotencyKey: randomUUID(),
  });
  const hasParent = async () => (await history(reader, conversationId)).some(row =>
    row.messageId === messageId && row.replyTo?.messageId === blockId &&
    row.from === writer.from && row.message === parent);
  await waitFor(hasParent, 'reader received original comment', 30000);
  await open(card);
  const target = replies(card).filter({ hasText: parent });
  await button(target, '回复').click();
  await input(card).fill(answer);
  await button(card, '取消回复').click();
  assert.equal(await input(card).inputValue(), answer);
  assert.equal(await card.locator('.feed-composer__reply-to').count(), 0);
  await button(target, '回复').click();
  await button(card, '取消回复').waitFor();
  if (mode === 'retry') return;
  await submit(card, answer);
  lab.replySent();
  const rows = (await history(reader, conversationId)).filter(row => row.message === answer);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].from, reader.from);
  assert.equal(rows[0].replyTo?.messageId, messageId);
  const left = value => card.locator('.feed-reply__text').filter({ hasText: value }).evaluate(node =>
    node.getBoundingClientRect().left);
  assert.ok(await left(answer) > await left(parent));
  const received = async () => (await history(writer, conversationId)).some(row =>
    row.from === reader.from && row.messageId === rows[0].messageId &&
    row.message === answer && row.replyTo?.messageId === messageId);
  await waitFor(received, 'author received reply to the original comment', 30000);
  await select(authorPage, conversationId);
  await quoted(authorPage, rows[0].messageId, messageId, answer, parent);
}

export async function beforeRemoval(lab) {
  const { page, authorPage, post, mode, reader, admissionId } = lab;
  const { conversationId, blockId } = post;
  const card = postCard(page, post);
  for (const view of [authorPage, page]) {
    await openList(view);
    const visible = postCard(view, post);
    await visible.waitFor();
    assert.ok((await visible.innerText()).includes(post.message));
  }
  if (mode === 'link') {
    lab.link = await share(authorPage, post);
    await select(page, conversationId);
    await chatPage(page).waitFor();
    await follow(page, post, lab.link, true);
  } else if (mode === 'locate') {
    await card.hover();
    await button(card, /^在对话中查看/).click();
    await item(page, blockId).and(page.locator('.chat-message--highlight')).waitFor();
    assert.ok((await item(page, blockId).innerText()).includes(post.message));
    await openList(page);
    await card.waitFor();
  } else if (mode === 'comment') {
    await open(card);
    await input(card).fill(lab.answer);
    assert.ok(await send(card).isEnabled());
  } else {
    await replyToWriter(lab, card);
  }
  const current = await admission(reader, post.org, conversationId);
  assert.equal(current.joinId, admissionId);
}
