/** Use the writer's posted data or copied reference as the only input to the reader. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { chatPage, recentConversation } from '../support/browser.mjs';
import { CONNECTED_READY, delay, waitFor } from '../support/home.mjs';
import { input, open, send, submit } from './feed-comments.mjs';
import { bar, button, postCard } from './journey.mjs';
import { chatCleared, observeClick, reloadDirectory, reloadEntry, reloadRead, reopenedState } from './reader-evidence.mjs';
import { admission, history } from './paired-session.mjs';
import { membershipRefusal } from './paired-membership.mjs';
import { openList, quoted, replies } from './post-room.mjs';
import { item, select } from './publication.mjs';

export async function withReaderChat(page, visit) {
  const [chat] = await Promise.all([
    page.waitForEvent('popup', { timeout: 8500 }),
    page.evaluate(() => { window.open(location.pathname, '_blank'); }),
  ]);
  try {
    chat.setDefaultTimeout(8500);
    await chat.locator(CONNECTED_READY).waitFor();
    assert.equal(new URL(chat.url()).origin, new URL(page.url()).origin);
    assert.ok(chat !== page && chat.context() === page.context());
    await page.bringToFront();
    return await visit(chat);
  } finally {
    await chat.close();
    await page.bringToFront();
  }
}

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
    page.waitForResponse(r => r.url() === new URL('/daemon/request/feed.blocks.ref.resolve', page.url()).href &&
      r.request().method() === 'POST' && r.request().frame() === page.mainFrame() && r.request().postDataJSON()?.ref === link),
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
    assert.ok(membershipRefusal(response.status(), body, 'feed.blocks.ref.resolve', post.conversationId, 'removed'));
    assert.ok(!(await page.locator('body').innerText()).includes(post.message));
    await page.keyboard.press('Escape');
    assert.equal(await card.count(), 0);
  }
}

async function createParent(lab) {
  const { writer, reader, post, parent } = lab;
  const { conversationId, blockId } = post;
  const { messageId } = await writer.call('conversations.post', {
    conversationId, feedBlockId: blockId, replyTo: blockId, message: parent, summary: parent,
    idempotencyKey: randomUUID(),
  });
  const hasParent = async () => (await history(reader, conversationId)).some(row =>
    row.messageId === messageId && row.replyTo?.messageId === blockId &&
    row.from === writer.from && row.message === parent);
  await waitFor(hasParent, 'reader received original comment', 30000);
  lab.parentId = messageId;
  return messageId;
}

async function replyToWriter(lab, card) {
  const { writer, reader, post: { conversationId }, parent, answer, authorPage, mode } = lab;
  const messageId = await createParent(lab);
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
  lab.answerId = rows[0].messageId;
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

async function originalChat(lab) {
  const { chat, post, mode, parent, parentId, answer, answerId } = lab;
  const { conversationId, blockId, message } = post;
  await chat.bringToFront();
  if (mode === 'locate') {
    await openList(chat);
    const source = postCard(chat, post);
    await source.hover();
    await button(source, /^在对话中查看/).click();
    await item(chat, blockId).and(chat.locator('.chat-message--highlight')).waitFor();
  } else {
    await select(chat, conversationId);
  }
  assert.ok((await item(chat, blockId).innerText()).includes(message));
  await quoted(chat, parentId, blockId, parent, message);
  lab.messages = [{ id: blockId, text: message }, { id: parentId, text: parent }];
  if (mode === 'reply') {
    await quoted(chat, answerId, parentId, answer, parent);
    lab.messages.push({ id: answerId, text: answer });
  }
  assert.equal(await recentConversation(chat, conversationId).getAttribute('aria-current'), 'true');
}

async function entryState(chat, group) {
  const list = chat.locator('.recents[data-recents]:visible');
  if (await list.count() !== 1) return null;
  const target = recentConversation(chat, group);
  const buttons = await target.count();
  const visible = buttons === 1 && await target.isVisible();
  return reloadEntry({
    status: await list.getAttribute('data-recents'), errors: await list.locator('.recents__error').count(),
    rows: await list.locator(`[data-conversation-id="${group}"]`).count(), buttons, visible,
    enabled: visible && await target.isEnabled(),
  });
}

async function reopened(chat, group, messages) {
  const history = [];
  let completeList = null;
  let latestDirectory = null;
  let navigation = 0;
  let pending = 0;
  let opened = false;
  let exposed = false;
  const origin = new URL(chat.url()).origin;
  function onNavigation(frame) {
    if (frame !== chat.mainFrame()) return;
    navigation++;
    completeList = null;
    opened = false;
    history.length = 0;
  }
  function observe(request) {
    const url = new URL(request.url());
    if (!navigation || request.method() !== 'POST' || url.origin !== origin || request.frame() !== chat.mainFrame()) return;
    const directory = url.pathname.endsWith('/conversations.list');
    if (!directory && !url.pathname.endsWith('/conversations.history')) return;
    const params = request.postDataJSON();
    if (directory) {
      if (params?.cursor !== undefined || !Array.isArray(params?.kinds) || !params.kinds.includes('group')) return;
      latestDirectory = request;
      completeList = null;
    } else if (params?.conversationId !== group) return;
    const page = navigation;
    const firstRead = !directory && opened && params.cursor === undefined && (params.mode === undefined || params.mode === 'tail');
    const index = history.length;
    if (firstRead) history.push(null);
    pending++;
    request.response().then(async response => {
      if (!response) return;
      const body = await response.json();
      if (directory) {
        if (page === navigation && request === latestDirectory && response.ok()) {
          completeList = reloadDirectory(group, params, body);
        }
      } else {
        const result = reloadRead(group, params.conversationId, body, messages, response.status());
        if (result === 'exposed') exposed = true;
        if (page === navigation && firstRead && (response.ok() || result !== 'read')) history[index] = result;
      }
    }).catch(() => {}).finally(() => { pending--; });
  }
  chat.on('framenavigated', onNavigation);
  chat.on('request', observe);
  try {
    await chat.reload({ waitUntil: 'domcontentloaded' });
    await chat.locator(CONNECTED_READY).waitFor();
    const deadline = Date.now() + 8500;
    let previous = null;
    while (Date.now() < deadline) {
      const state = await entryState(chat, group);
      if (exposed) return 'exposed';
      if (state && previous === state && completeList && !pending) {
        if (state === 'disabled' || (state === 'removed' && completeList === 'absent')) return state;
        if (state === 'open') {
          const target = recentConversation(chat, group);
          await observeClick(chat, target, () => { opened = true; });
          const selected = recentConversation(chat, group).and(chat.locator('[aria-current="true"]'));
          const view = chatPage(chat);
          const end = Date.now() + 8500;
          while (Date.now() < end) {
            const status = await view.isVisible() ? await view.getAttribute('data-chat-status') : null;
            const result = reopenedState(history, await selected.isVisible(), status);
            if (exposed) return 'exposed';
            if (!pending && result) return result;
            await delay(100);
          }
          return exposed ? 'exposed' : null;
        }
      }
      previous = state;
      await delay(120);
    }
    return exposed ? 'exposed' : null;
  } catch (error) {
    if (exposed) return 'exposed';
    if (error.name !== 'TimeoutError') throw error;
    return null;
  } finally {
    chat.off('framenavigated', onNavigation);
    chat.off('request', observe);
  }
}

export async function removedChat({ chat, messages, post }, own) {
  for (const [i, message] of messages.entries()) {
    const rows = own.filter(row => row.messageId === message.id);
    assert.equal(rows.length, 1);
    assert.equal(rows[0].message, message.text);
    if (i) assert.equal(rows[0].replyTo?.messageId, messages[i - 1].id);
  }
  const cleared = async () => chatCleared(messages, await chat.evaluate(() => {
    const ids = (selector, attr) => [...document.querySelectorAll(selector)].map(node => node.getAttribute(attr));
    return {
      rows: ids('[data-message-id]', 'data-message-id'),
      highlights: ids('.chat-message--highlight', 'data-message-id'),
      quotes: ids('[data-quote-id]', 'data-quote-id'),
      text: document.body.innerText,
    };
  }));
  await chat.bringToFront();
  await chat.locator(CONNECTED_READY).waitFor();
  await waitFor(cleared, 'original group messages and quoted content cleared', 8500);
  await delay(500);
  assert.ok(await cleared());
  const state = await reopened(chat, post.conversationId, messages);
  console.log('post-removal group after reload', state ?? 'unconfirmed');
  assert.notEqual(state, 'exposed');
  assert.ok(await cleared());
  return state;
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
    await createParent(lab);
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
  if (mode === 'reply' || mode === 'locate') await originalChat(lab);
  const current = await admission(reader, post.org, conversationId);
  assert.equal(current.joinId, admissionId);
}
