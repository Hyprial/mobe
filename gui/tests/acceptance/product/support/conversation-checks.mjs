import assert from 'node:assert/strict';
import { historyId } from '../../../../scripts/user-dm-acceptance.mjs';
import { waitFor } from '../../support/home.mjs';

export function checkPosted(info, expected, { params, result }, row) {
  assert.equal(params.conversationId, info.group);
  assert.equal(params.replyTo, expected.quote?.messageId);
  assert.deepEqual(params.mentions ?? [], expected.mentions);
  assert.equal(result.actingPrincipal, 'user:' + info.uidB);
  assert.equal(params.message, expected.text);
  assert.equal(result.conversationId, info.group);
  assert.equal(row.messageId, result.messageId);
  assert.equal(row.conversationId, info.group);
  assert.equal(row.from, 'user:' + info.uidB);
  if (row.author !== undefined) assert.equal(row.author, row.from);
  assert.equal(row.message, expected.text);
  assert.deepEqual(row.mentions ?? [], expected.mentions);
  assert.deepEqual(row.replyTo, expected.quote);
}

export function quoteRow(item) {
  const shown = node => Boolean(node?.checkVisibility({ opacityProperty: true, visibilityProperty: true }) &&
    node.getBoundingClientRect().width && node.getBoundingClientRect().height);
  const stream = item.closest('.chat-stream');
  const visibleMention = node => {
    if (!stream || !shown(node)) return false;
    const rect = node.getBoundingClientRect();
    const box = stream.getBoundingClientRect();
    const left = box.left + stream.clientLeft;
    const top = box.top + stream.clientTop;
    return Math.max(rect.left, left, 0) < Math.min(rect.right, left + stream.clientWidth, innerWidth) &&
      Math.max(rect.top, top, 0) < Math.min(rect.bottom, top + stream.clientHeight, innerHeight);
  };
  const body = item.querySelector('.chat-message__bubble');
  const buttons = [...item.querySelectorAll('.chat-message__quote')];
  const author = node => node.querySelector('.chat-message__quote-author');
  const excerpt = node => node.querySelector('.chat-message__quote-text');
  return {
    rendered: {
      body: shown(body) ? body.innerText : null,
      mentions: [...item.querySelectorAll('.chat-message__bubble > .chat-message__mention')]
        .map(node => visibleMention(node) ? node.textContent : null),
      button: buttons.every(shown),
      author: buttons.every(node => shown(author(node))),
      excerpt: buttons.every(node => shown(excerpt(node))),
    },
    previews: buttons.map(node => ({
      id: node.dataset.quoteId, name: author(node)?.textContent, excerpt: excerpt(node)?.textContent,
    })),
  };
}

export function checkQuotePreview(previews, quote, name, rendered, text, mentions = []) {
  assert.equal(rendered.body, text);
  assert.deepEqual(rendered.mentions ?? [], mentions);
  if (quote) assert.ok(rendered.button && rendered.author && rendered.excerpt);
  assert.deepEqual(previews, quote
    ? [{ id: quote.messageId, name, excerpt: quote.excerpt }]
    : []);
}

export function receivedPage(info, side, calls, receipt) {
  const writer = side === 'A' ? 'B' : 'A';
  const success = method => calls.filter(c => c.method === method && c.answer?.ok);
  const heads = success('conversations.list').flatMap(c => c.answer.result.conversations);
  for (const call of success('conversations.history')) {
    const page = call.answer.result;
    if (historyId(info, side, writer, heads, [page], receipt.messageId) !== receipt.messageId) continue;
    assert.ok(call.params.conversationId);
    assert.equal(call.params.conversationId, page.conversationId);
    assert.equal(page.legacyConversationId, receipt.conversationId);
    return page;
  }
}

const marks = (calls, group, id) => calls.filter(c => c.method === 'conversations.read.mark' &&
  c.params.conversationId === group && c.params.throughMessageId === id);

export function unreadCount(badge) {
  return badge.querySelector(':scope > [aria-hidden="true"]')?.textContent.trim();
}

export function beforeOpen(calls, group, id) {
  assert.equal(marks(calls, group, id).length, 0);
  return calls.length;
}

export function watchRead(button, { group, id }) {
  const events = [];
  const only = (root, selector) => {
    const all = root?.querySelectorAll(selector);
    return all?.length === 1 ? all[0] : null;
  };
  const visible = () => {
    const selected = only(document, 'nav[data-recents="ready"] [data-conversation-id] button[aria-current="true"]');
    if (selected?.closest('[data-conversation-id]')?.dataset.conversationId !== group) return false;
    const chat = only(document, 'section[data-page="chat"]');
    if (chat?.dataset.chatKind !== 'group') return false;
    const stream = only(chat, '.chat-stream');
    const row = only(chat, 'li[data-message-id="' + CSS.escape(id) + '"]');
    if (!row || !stream?.contains(row)) return false;
    const bubble = only(row, '.chat-message__bubble');
    if (!bubble?.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return false;
    const rect = bubble.getBoundingClientRect();
    const box = stream.getBoundingClientRect();
    const left = box.left + stream.clientLeft;
    const top = box.top + stream.clientTop;
    return Math.max(rect.left, left, 0) < Math.min(rect.right, left + stream.clientWidth, innerWidth) &&
      Math.max(rect.top, top, 0) < Math.min(rect.bottom, top + stream.clientHeight, innerHeight);
  };
  const click = event => {
    if (event.isTrusted && event.composedPath().includes(button)) events.push('click');
  };
  const original = window.fetch;
  function observe(input, init) {
    const url = new URL(input instanceof Request ? input.url : input, location.href);
    if (url.origin === location.origin && url.pathname === '/daemon/request/conversations.read.mark' &&
      init?.method === 'POST' && typeof init.body === 'string') {
      const params = JSON.parse(init.body);
      if (params.conversationId === group && params.throughMessageId === id) {
        if (visible()) events.push('visible');
        events.push('request');
      }
    }
    return Reflect.apply(original, this, arguments);
  }
  window.addEventListener('click', click, true);
  window.fetch = observe;
  return {
    events,
    close() {
      window.removeEventListener('click', click, true);
      if (window.fetch === observe) window.fetch = original;
    },
  };
}

export async function finishRead(confirmed, waitForBadgeRemoval) {
  await waitFor(confirmed, 'read through visible message');
  await waitForBadgeRemoval();
  assert.equal(await confirmed(), true);
}

export function readConfirmed(calls, group, id, since, events) {
  const matching = marks(calls.slice(since), group, id);
  if (!matching.length) return false;
  assert.equal(matching.length, 1);
  const [call] = matching;
  if (!call?.answer) return false;
  assert.deepEqual(events, ['click', 'visible', 'request']);
  assert.equal(call.answer.ok, true);
  assert.equal(call.answer.result.conversationId, group);
  assert.equal(call.answer.result.lastReadMessageId, id);
  assert.equal(call.answer.result.unreadCount, 0);
  return true;
}
