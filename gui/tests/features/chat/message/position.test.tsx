// @vitest-environment jsdom
import { act, fireEvent, render } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { ChatView, chatViewModel } from '../../../../src/features/chat';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function locate(bottom: number) {
  const targetId = 'g.' + 'g'.repeat(26);
  const message = (id: string) => ({ id, targetId, text: id, author: 'assistant' as const });
  const events = Array.from({ length: 6 }, (_, i) => ({
    id: 'event-' + i, targetId, text: '成员加入', author: 'system' as const,
  }));
  const mark = vi.fn();
  const focusRequest = {};
  const page = (added = false) => {
    const model = chatViewModel({
      subject: { kind: 'group', id: targetId, title: '群', avatar: { kind: 'group', name: '群', members: [] }, panel: null },
      now: 0, focusMessageId: 'hit',
      history: { status: 'ready', messages: [message('hit'), message('last'), ...events, ...(added ? [message('new')] : [])] },
    });
    return <ChatView model={model} focusRequest={focusRequest} actions={{
      onDraftChange: vi.fn(), onOpenReference: vi.fn(), latestReadableId: added ? 'new' : 'last', onLatestVisible: mark,
    }} />;
  };
  const observers = new Set<() => void>();
  vi.stubGlobal('ResizeObserver', class {
    private readonly notify: () => void;
    constructor(notify: () => void) { this.notify = notify; }
    observe(node: HTMLElement) {
      if (node.matches('.chat-stream, .chat-stream__list')) observers.add(this.notify);
    }
    disconnect() { observers.delete(this.notify); }
    unobserve() {}
  });
  let height = 400;
  let contentHeight = 1600;
  const original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView');
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
    configurable: true, value(this: HTMLElement) {
      const node = this.closest<HTMLElement>('.chat-stream');
      if (!node) return;
      Object.defineProperties(node, { clientHeight: { get: () => height }, scrollHeight: { get: () => contentHeight } });
      node.getBoundingClientRect = () => new DOMRect(0, 0, 360, height);
      const last = node.querySelector<HTMLElement>('[data-message-id="last"]')!;
      last.getBoundingClientRect = () => new DOMRect(0, bottom - 40, 320, 40);
      node.scrollTop = 280;
    },
  });
  const view = (() => {
    try { return render(page()); }
    finally {
      if (original) Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', original);
      else Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView');
    }
  })();
  const node = view.container.querySelector<HTMLElement>('.chat-stream')!;
  expect(node.scrollTop).toBe(280);
  expect(node.querySelectorAll('.chat-stream__event')).toHaveLength(6);
  return {
    node, mark, append: () => { contentHeight += 900; view.rerender(page(true)); },
    resize(size: number, edge: number, content = contentHeight) {
      height = size;
      bottom = edge;
      contentHeight = content;
      node.scrollTop = Math.min(node.scrollTop, Math.max(0, contentHeight - height));
      act(() => observers.forEach(notify => notify()));
    },
  };
}

it.each([[500, 480], [400, 385]])('marks a newly visible row after resizing or reflow without scrolling (%i, %i)', (height, edge) => {
  const { node, mark, resize } = locate(480);
  expect(mark).not.toHaveBeenCalled();
  resize(height, edge);
  expect(node.scrollTop).toBe(280);
  expect(mark).toHaveBeenCalled();
});

it.each([[1600, 1600], [400, 400]])('resumes following when the whole stream fits without a scroll event (%i, %i)', (height, content) => {
  const { node, resize, append } = locate(480);
  resize(height, 360, content);
  expect(node.scrollTop).toBe(0);
  append();
  expect(node.scrollTop).toBeGreaterThanOrEqual(node.scrollHeight - node.clientHeight);
});

it.each([0, 1, 2])('resizes without scrolling and leaves %i pixels below the viewport', gap => {
  const { node, resize, append } = locate(480);
  resize(1320 - gap, 480);
  expect(node.scrollTop).toBe(280);
  expect(node.scrollHeight - node.clientHeight - node.scrollTop).toBe(gap);
  append();
  if (gap <= 1) expect(node.scrollTop).toBeGreaterThanOrEqual(node.scrollHeight - node.clientHeight);
  else expect(node.scrollTop).toBe(280);
});

it('keeps the reading position after resize when only the trailing events overflow', () => {
  const { node, mark, resize, append } = locate(480);
  resize(500, 480);
  expect(mark).toHaveBeenCalled();
  append();
  expect(node.scrollTop).toBe(280);
});

it('rechecks the focused row when a hidden window returns without following the bottom', () => {
  const { node, mark, resize } = locate(480);
  const state = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
  resize(500, 480);
  expect(mark).not.toHaveBeenCalled();
  state.mockReturnValue('visible');
  fireEvent(document, new Event('visibilitychange'));
  expect(mark).toHaveBeenCalled();
  expect(node.scrollTop).toBe(280);
});

it('keeps the reading position when group events follow the visible last readable message', () => {
  const { node, mark, append } = locate(380);
  expect(mark).toHaveBeenCalled();
  fireEvent.scroll(node);
  mark.mockClear();
  append();
  expect(node.scrollTop).toBe(280);
  expect(mark).not.toHaveBeenCalled();
});

it('does not mark the temporary bottom position before locating the search result', () => {
  vi.spyOn(Element.prototype, 'clientHeight', 'get').mockReturnValue(400);
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 320, 300));
  const { mark } = locate(480);
  expect(mark).not.toHaveBeenCalled();
});
