/** F21.03. Separate history evidence from a click that actually reveals the full question. */
import assert from 'node:assert/strict';
import { chatPage, recentConversation } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { bar, button } from './journey.mjs';
import { awaitMountedReply, landed, chatSnapshot, olderQuestions, pagePadding, quotedExchange } from './dialogue-evidence.mjs';

export async function fillPage(ipc, { inbox, target, thread }) {
  const ids = new Map();
  for (let index = 0; index < 50; index++) {
    const message = '查找原问题前的会话记录 ' + (index + 1);
    const result = await ipc('message.send', {
      from: inbox, to: [target], conversationId: thread, message, summary: message,
      idempotencyKey: 'history-padding-' + index,
    });
    assert.equal(result?.conversationId, thread);
    assert.ok(result.messageId && !ids.has(result.messageId));
    ids.set(result.messageId, message);
  }
  return ids;
}

async function evidence(ipc, actors, id, prompts, padding) {
  const read = (mode, cursor) => ipc('conversations.history', {
    from: actors.inbox, conversationId: id, mode, limit: 50, ...(cursor ? { cursor } : {}),
  });
  const tail = await read('tail');
  const cursor = tail?.nextOlderCursor ?? tail?.nextCursor;
  assert.ok(cursor);
  const older = await read('older', cursor);
  assert.ok(olderQuestions(tail.entries, older?.entries, prompts));
  const rows = [...older.entries, ...tail.entries];
  assert.ok(pagePadding(actors, rows, padding));
  for (const item of prompts) assert.ok(quotedExchange(actors, rows, item));
}

async function selected(page, id) {
  const active = page.getByRole('navigation', { name: '最近对话' })
    .locator('[data-conversation-id] [aria-current="true"]');
  assert.equal(await active.count(), 1);
  assert.equal(await active.evaluate(node => node.closest('[data-conversation-id]').dataset.conversationId), id);
}

function answerSnapshot(nodes) {
  const visible = node => node.getClientRects().length > 0 &&
    node.checkVisibility({ visibilityProperty: true, opacityProperty: true });
  const selected = [];
  const answers = [];
  for (const node of nodes) {
    if (!node.hasAttribute('data-message-id')) {
      selected.push(visible(node) ? node.closest('[data-conversation-id]').dataset.conversationId : null);
      continue;
    }
    const bubbles = node.querySelectorAll('.chat-message__bubble');
    const sources = [...node.querySelectorAll('[data-quote-id]')].map(quote => {
      const labels = quote.querySelectorAll('.chat-message__quote-text');
      return {
        messageId: quote.dataset.quoteId,
        visible: labels.length === 1 && visible(quote) && visible(labels[0]),
        excerpt: labels[0]?.innerText,
      };
    });
    answers.push({
      id: node.dataset.messageId, visible: bubbles.length === 1 && visible(bubbles[0]),
      text: bubbles[0]?.innerText, sources,
    });
  }
  return { selected, answers };
}

async function quoteFor(page, id, item) {
  const active = page.getByRole('navigation', { name: '最近对话' })
    .locator('[data-conversation-id] [aria-current="true"]');
  const reply = chatPage(page).locator('[data-message-id="' + item.reply.id + '"]');
  await awaitMountedReply(() => active.or(reply).evaluateAll(answerSnapshot), id, item, waitFor);
  return reply.locator('[data-quote-id="' + item.mid + '"]');
}

async function locate(page, id, item, cold) {
  const chat = chatPage(page);
  const quote = await quoteFor(page, id, item);
  const target = chat.locator('[data-message-id="' + item.mid + '"]');
  const marked = chat.locator('.chat-message--highlight[data-message-id]');
  if (cold) assert.equal(await target.count(), 0);
  assert.equal(await target.and(marked).count(), 0);
  await quote.click();
  await waitFor(async () => landed((await page.evaluate(chatSnapshot, { highlighted: true })).messages, item),
    'highlight on the original question in the chat viewport', 8500);
  assert.equal(await target.count(), 1);
  await selected(page, id);
}

export async function replyLocations({ page, ipc, actors, id, prompts, padding }) {
  const verify = () => evidence(ipc, actors, id, prompts, padding);
  const readBoth = async () => {
    for (const prompt of prompts) await locate(page, id, prompt, false);
    await verify();
  };
  await verify();
  for (const prompt of prompts) await quoteFor(page, id, prompt);
  for (const prompt of prompts) {
    await page.reload();
    await recentConversation(page, id).click();
    await locate(page, id, prompt, true);
  }
  await button(bar(page), /^动态/).click();
  await recentConversation(page, id).click();
  await readBoth();
  console.log('two older questions located independently and after reopen');
  return readBoth;
}
