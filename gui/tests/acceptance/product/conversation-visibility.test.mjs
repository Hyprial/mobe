// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import * as checks from './support/conversation-checks.mjs';

const group = 'g.a';
const id = 'm';
const params = { conversationId: group, throughMessageId: id };
const mark = () => window.fetch('/daemon/request/conversations.read.mark', {
  method: 'POST', body: JSON.stringify(params),
});
const rect = (left, top, width, height) => ({ left, top, width, height, bottom: top + height, right: left + width });

function chat() {
  document.body.innerHTML = `
    <nav data-recents="ready"><li data-conversation-id="g.a"><button aria-current="true">群</button></li></nav>
    <section data-page="chat" data-chat-kind="group"><div class="chat-stream">
      <ol><li data-message-id="m"><div class="chat-message__bubble"><span class="chat-message__mention">@Code</span> hello</div></li></ol>
    </div></section>`;
  const button = document.querySelector('button');
  const stream = document.querySelector('.chat-stream');
  const row = stream.querySelector('li');
  const bubble = row.querySelector('div');
  const mention = bubble.querySelector('span');
  vi.stubGlobal('fetch', vi.fn());
  vi.stubGlobal('CSS', { escape: value => value });
  for (const node of [stream, bubble, mention]) {
    node.checkVisibility = () => node.style.opacity !== '0';
    node.getBoundingClientRect = () => rect(50, 170, 100, 30);
  }
  stream.getBoundingClientRect = () => rect(40, 100, 300, 100);
  Object.defineProperties(stream, { clientWidth: { value: 300 }, clientHeight: { value: 100 } });
  Object.defineProperty(bubble, 'innerText', { get: () => bubble.textContent });
  return { button, stream, row, bubble, mention };
}

afterEach(() => {
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});

describe('F10.08 read observation', () => {
  it('reads just the badge number while retaining the accessible unread label', () => {
    const badge = document.createElement('span');
    badge.innerHTML = '<span aria-hidden="true">1</span><span class="ui-visually-hidden">，1 条未读</span>';
    expect(checks.unreadCount(badge)).toBe('1');
    badge.firstElementChild.textContent = '2';
    expect(checks.unreadCount(badge)).toBe('2');
    badge.firstElementChild.remove();
    expect(checks.unreadCount(badge)).toBeUndefined();
  });

  function observe(change) {
    const view = chat();
    const trace = checks.watchRead(view.button, { group, id });
    try {
      change(view);
      mark();
      return trace.events;
    } finally {
      trace.close();
    }
  }

  it('accepts an immediate request at the bottom of the message scroller', () => {
    expect(observe(() => {})).toEqual(['visible', 'request']);
  });

  it.each([
    ['above', rect(50, 70, 100, 30)],
    ['below', rect(50, 200, 100, 30)],
    ['left', rect(10, 110, 30, 30)],
  ])('rejects a fully clipped message %s', (_, box) => {
    expect(observe(({ bubble }) => { bubble.getBoundingClientRect = () => box; })).toEqual(['request']);
  });

  it.each([[-30, ['request']], [-29, ['visible', 'request']]])(
    'checks the viewport separately from the scroller at y=%i', (top, expected) => {
      expect(observe(({ stream, bubble }) => {
        stream.getBoundingClientRect = () => rect(40, -50, 300, 100);
        bubble.getBoundingClientRect = () => rect(50, top, 100, 30);
      })).toEqual(expected);
    },
  );

  it('rejects the same message id in another selected group', () => {
    expect(observe(({ button }) => { button.parentElement.dataset.conversationId = 'g.b'; })).toEqual(['request']);
  });

  it('rejects duplicate target rows', () => {
    expect(observe(({ row }) => row.after(row.cloneNode(true)))).toEqual(['request']);
  });

  it('checks again after the badge disappears, even before the second response', async () => {
    const events = ['click', 'visible', 'request'];
    const calls = [{ method: 'conversations.read.mark', params,
      answer: { ok: true, result: { conversationId: group, lastReadMessageId: id, unreadCount: 0 } } }];
    const confirmed = async () => checks.readConfirmed(calls, group, id, 0, [...events]);
    expect(await confirmed()).toBe(true);
    await expect(checks.finishRead(confirmed, async () => {
      events.push('visible', 'request');
    })).rejects.toThrow();
  });
});

describe('F12.03 inline mentions', () => {
  it.each([
    ['scroller', rect(40, 100, 300, 100), rect(50, 70, 50, 30), rect(50, 71, 50, 30)],
    ['viewport', rect(40, -50, 300, 100), rect(50, -30, 50, 30), rect(50, -29, 50, 30)],
    ['horizontal', rect(40, 100, 300, 100), rect(340, 130, 50, 30), rect(339, 130, 50, 30)],
  ])('rejects a mention clipped by the %s and accepts it once visible', (_, area, hidden, shown) => {
    const { row, stream, bubble, mention } = chat();
    stream.getBoundingClientRect = () => area;
    bubble.getBoundingClientRect = () => rect(40, area.top, 360, 100);
    const verify = () => {
      const { previews, rendered } = checks.quoteRow(row);
      checks.checkQuotePreview(previews, undefined, undefined, rendered, '@Code hello', ['@Code']);
    };
    mention.getBoundingClientRect = () => hidden;
    expect(verify).toThrow();
    mention.getBoundingClientRect = () => shown;
    verify();
  });

  it.each(['visible', 'transparent', 'plain text'])('checks the mention itself when %s', mode => {
    const { row, mention } = chat();
    if (mode === 'transparent') mention.style.opacity = '0';
    if (mode === 'plain text') mention.replaceWith(mention.textContent);
    const { previews, rendered } = checks.quoteRow(row);
    const verify = () => checks.checkQuotePreview(previews, undefined, undefined, rendered, '@Code hello', ['@Code']);
    if (mode === 'visible') verify();
    else expect(verify).toThrow();
  });
});
