/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Rewrites the surviving user behaviors of the deleted `AgentChatSection` workspace tests onto `ChatView`,
 *   `ConnectedRecents`, `ObjectPanelFrame`, and `useChatController`:
 *   inline system event rows with time separators, empty directory and invalid route isolation, literal message
 *   rendering without HTML injection, stale/error/loading history states without false empty claims, route-switch
 *   error isolation, default read-only and object-panel trigger gating, bottom-pinned scroll follow, object panel
 *   open/close, displayName rendering without repeating raw agent URIs, user message delivery labels, and header
 *   back-button/subject-pill ordering.
 * - Per-conversation draft preservation is already covered in `gui/tests/chat.test.tsx` and is not duplicated here.
 * - jsdom evidence with hand-written ports only; it proves neither a real daemon nor a browser.
 */
import { useState } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { ObjectPanelFrame, ShellLayoutContext } from '../../src/components/shell';
import {
  ChatView,
  ConnectedRecents,
  chatViewModel,
  useChatController,
  type ChatActions,
  type ChatSubjectModel,
} from '../../src/features/chat';
import type { MessageReadApi } from '../../src/features/chat-channels';
import type { ConversationMessage } from '../../src/state/gui-view-model';
import type { GuiRoute, ObjectPanelSubject } from '../../src/state/routes';

const OWNER = 'user:owner';
const AGENT_A_URI = 'agent:owner:node:researcher';
const AGENT_B_URI = 'agent:owner:node:editor';
const AGENT_A_ID = 'a.researcheraaaaaaaaaaaaaaaa';
const AGENT_B_ID = 'a.editoraaaaaaaaaaaaaaaaaaaa';
const DOC_A = 'c.aaaaaaaaaaaaaaaaaaaaaaaaaa';
const DOC_B = 'c.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const SEND_A = 'dc.aaaaaaaaaaaaaaaaaaaaaaaaaa';
const SEND_B = 'dc.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const NOW = new Date(2026, 11, 9, 21, 0).getTime();

const SUBJECT_A: ChatSubjectModel = {
  kind: 'direct',
  id: DOC_A,
  title: '研究者',
  avatar: { kind: 'agent', name: '研究者' },
  panel: { kind: 'agent', agentId: AGENT_A_ID },
};

const NOOP: ChatActions = { onDraftChange: vi.fn(), onOpenReference: vi.fn() };

function msg(id: string, text = id, extra: Partial<ConversationMessage> = {}): ConversationMessage {
  return { id, targetId: AGENT_A_URI, author: 'assistant', text, ...extra };
}

function streamNode(container: HTMLElement): HTMLElement {
  const node = container.querySelector<HTMLElement>('.chat-stream');
  if (!node) throw new Error('missing .chat-stream');
  return node;
}

function scrollMetrics(node: HTMLElement, top: number, height = 1000, viewport = 200) {
  Object.defineProperties(node, {
    scrollHeight: { configurable: true, value: height },
    clientHeight: { configurable: true, value: viewport },
  });
  node.scrollTop = top;
  fireEvent.scroll(node);
}

function makeCapabilities(overrides: {
  entries?: Array<{ documentId: string; conversationId: string; peer: string; lastMessageAtMs: number }>;
  targets?: Array<{ targetKind: string; targetUri: string; actor: string | null; deliverable: boolean; agentId?: string; displayName?: string }>;
  history?: MessageReadApi['history'];
} = {}): GuiCapabilities {
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({
      entries: overrides.entries ?? [
        { documentId: DOC_A, conversationId: SEND_A, peer: AGENT_A_URI, lastMessageAtMs: NOW },
        { documentId: DOC_B, conversationId: SEND_B, peer: AGENT_B_URI, lastMessageAtMs: NOW - 1000 },
      ],
      groups: [],
      nextCursor: null,
      recordAvailable: true,
    }),
    history: overrides.history ?? (async () => ({ entries: [], nextCursor: null, recordAvailable: true })),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  return {
    ...createWebGuiCapabilities(),
    messageRead: read,
    chatTargets: async () => overrides.targets ?? [
      { targetKind: 'agent', targetUri: AGENT_A_URI, actor: AGENT_A_URI, deliverable: true, agentId: AGENT_A_ID, displayName: '研究者' },
      { targetKind: 'agent', targetUri: AGENT_B_URI, actor: AGENT_B_URI, deliverable: true, agentId: AGENT_B_ID, displayName: '编辑' },
    ],
    chatSession: { actor: OWNER, generation: 'one' },
  };
}

function ConnectedHarness({
  capabilities,
  route,
  navigate = vi.fn(),
  openPanel,
}: {
  readonly capabilities: GuiCapabilities;
  readonly route: { readonly conversationId?: string; readonly targetUri?: string };
  readonly navigate?: (route: GuiRoute) => void;
  readonly openPanel?: (subject: ObjectPanelSubject) => void;
}) {
  const chat = useChatController({ capabilities, route, navigate, openPanel });
  return <ChatView {...chat} />;
}

describe('ChatView workspace behaviors', () => {
  it('renders system messages inline as event lines with time separators while leaving ordinary messages visible', () => {
    const createdAt = new Date(2026, 11, 9, 20, 40).toISOString();
    const model = chatViewModel({
      subject: SUBJECT_A,
      now: NOW,
      history: {
        status: 'ready',
        messages: [
          msg('normal', '测试成功'),
          msg('task', 'workflow: wf-3017fd4ce4b84e2db1fa2bb929a0bfbe#execute', { author: 'system', createdAt }),
        ],
      },
    });
    render(<ChatView model={model} actions={NOOP} />);

    expect(screen.getByText('测试成功')).toBeVisible();
    const eventRow = screen.getByText('workflow: wf-3017fd4ce4b84e2db1fa2bb929a0bfbe#execute');
    expect(eventRow).toHaveClass('chat-stream__event');
    expect(screen.getByRole('separator', { name: '今天 20:40' })).toBeInTheDocument();
  });

  it('handles empty directory and invalid route selection without leaking messages or issuing intents', async () => {
    const emptyCaps = makeCapabilities({ entries: [], targets: [] });
    const onOpen = vi.fn();
    const view = render(
      <>
        <ConnectedRecents capabilities={emptyCaps} ports={{ avatar: {} }} selectedId={null} onOpen={onOpen} />
        <ConnectedHarness capabilities={emptyCaps} route={{}} />
      </>,
    );
    expect(await screen.findByText('还没有对话')).toBeVisible();
    expect(screen.getByText('选择一个对话')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
    expect(onOpen).not.toHaveBeenCalled();
    view.unmount();

    const populated = makeCapabilities({
      history: async () => ({
        entries: [{
          kind: 'message', messageId: 'm-priv', conversationId: SEND_A, from: AGENT_A_URI, to: OWNER,
          intent: 'request', createdAtMs: NOW - 1000, message: 'private', origin: {}, messageClass: 'interaction',
        }],
        nextCursor: null,
        recordAvailable: true,
      }),
    });
    const { container } = render(<ConnectedHarness capabilities={populated} route={{ conversationId: 'c.missing' }} />);
    await waitFor(() => expect(container.querySelector('[data-page="chat"]')).toHaveAttribute('data-chat-status', 'loading'));
    expect(screen.queryByText('private')).not.toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
  });

  it('projects row selection as an intent and displays literal message text without HTML injection', async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    const caps = makeCapabilities({
      history: async (documentId) => ({
        entries: documentId === DOC_A
          ? [{
            kind: 'message', messageId: 'a1', conversationId: SEND_A, from: AGENT_A_URI, to: OWNER,
            intent: 'request', createdAtMs: NOW - 1000, message: '<b>原样文本</b>', origin: {}, messageClass: 'interaction',
          }]
          : [{
            kind: 'message', messageId: 'b1', conversationId: SEND_B, from: AGENT_B_URI, to: OWNER,
            intent: 'request', createdAtMs: NOW - 1000, message: 'B 私有消息', origin: {}, messageClass: 'interaction',
          }],
        nextCursor: null,
        recordAvailable: true,
      }),
    });
    render(
      <>
        <ConnectedRecents capabilities={caps} ports={{ avatar: {} }} selectedId={DOC_A} onOpen={onOpen} />
        <ConnectedHarness capabilities={caps} route={{ conversationId: DOC_A }} />
      </>,
    );

    const list = await screen.findByRole('list', { name: '消息' });
    expect(within(list).getByText('<b>原样文本</b>')).toBeInTheDocument();
    expect(list.querySelector('b')).toBeNull();
    expect(screen.queryByText('B 私有消息')).not.toBeInTheDocument();

    const nav = screen.getByRole('navigation', { name: '最近对话' });
    await user.click(within(nav).getByRole('button', { name: /编辑/ }));
    expect(onOpen).toHaveBeenCalledExactlyOnceWith(DOC_B);
  });

  it('retains prior messages with a stale notice on error and stale ready history without claiming empty history', () => {
    const { rerender } = render(
      <ChatView
        model={chatViewModel({
          subject: SUBJECT_A,
          now: NOW,
          history: { status: 'error', error: '读取失败', stale: true, messages: [msg('m1', '已有记录')] },
        })}
        actions={NOOP}
      />,
    );
    expect(screen.getByText('已有记录')).toBeVisible();
    expect(screen.getByText('读取失败')).toHaveAttribute('role', 'status');
    expect(screen.queryByText('还没有消息')).not.toBeInTheDocument();

    rerender(
      <ChatView
        model={chatViewModel({
          subject: SUBJECT_A,
          now: NOW,
          history: { status: 'ready', stale: true, messages: [msg('m2', '旧快照')] },
        })}
        actions={NOOP}
      />,
    );
    expect(screen.getByText('旧快照')).toBeVisible();
    expect(screen.getByText('最新消息暂时读不到。')).toHaveAttribute('role', 'status');
    expect(screen.queryByText('还没有消息')).not.toBeInTheDocument();
  });

  it.each(['loading', 'error'] as const)('shows %s without messages honestly without claiming empty history', (status) => {
    render(
      <ChatView
        model={chatViewModel({ subject: SUBJECT_A, now: NOW, history: { status, messages: [] } })}
        actions={NOOP}
      />,
    );
    expect(screen.getByText(status === 'loading' ? '正在读取消息' : '消息读取失败')).toBeVisible();
    expect(screen.queryByText('还没有消息')).not.toBeInTheDocument();
  });

  it('shows ready empty history and does not leak a previous conversation’s error after switching routes', async () => {
    const caps = makeCapabilities({
      history: async (documentId) => {
        if (documentId === DOC_A) throw new Error('旧对象错误');
        return { entries: [], nextCursor: null, pageCompleteness: 'complete', recordAvailable: true };
      },
    });
    const view = render(<ConnectedHarness capabilities={caps} route={{ conversationId: DOC_A }} />);
    expect(await screen.findByText(/旧对象错误/)).toBeVisible();

    view.rerender(<ConnectedHarness capabilities={caps} route={{ conversationId: DOC_B }} />);
    expect(await screen.findByText('还没有消息')).toBeVisible();
    expect(screen.queryByText(/旧对象错误/)).not.toBeInTheDocument();
  });

  it('defaults to readonly and gates the object panel trigger on subject.panel and onOpenPanel', async () => {
    const user = userEvent.setup();
    const onOpenPanel = vi.fn();
    const { rerender } = render(
      <ChatView
        model={chatViewModel({ subject: SUBJECT_A, now: NOW, history: { status: 'ready', messages: [] } })}
        actions={NOOP}
      />,
    );
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '打开对象面板' })).not.toBeInTheDocument();

    rerender(
      <ChatView
        model={chatViewModel({ subject: SUBJECT_A, now: NOW, history: { status: 'ready', messages: [] } })}
        actions={{ ...NOOP, onOpenPanel }}
      />,
    );
    await user.click(screen.getByRole('button', { name: '打开对象面板' }));
    expect(onOpenPanel).toHaveBeenCalledTimes(1);

    rerender(
      <ChatView
        model={chatViewModel({ subject: { ...SUBJECT_A, panel: null }, now: NOW, history: { status: 'ready', messages: [] } })}
        actions={{ ...NOOP, onOpenPanel }}
      />,
    );
    expect(screen.queryByRole('button', { name: '打开对象面板' })).not.toBeInTheDocument();
  });

  it('leaves late messages alone while scrolled up and follows new messages only when already at the bottom', () => {
    const base = { subject: SUBJECT_A, now: NOW };
    const { container, rerender } = render(
      <ChatView
        model={chatViewModel({ ...base, history: { status: 'ready', messages: [msg('a1')] } })}
        actions={NOOP}
      />,
    );
    const scroller = streamNode(container);
    scrollMetrics(scroller, 120, 1000, 200);
    rerender(
      <ChatView
        model={chatViewModel({ ...base, history: { status: 'ready', messages: [msg('a1'), msg('a2')] } })}
        actions={NOOP}
      />,
    );
    expect(scroller.scrollTop).toBe(120);

    scrollMetrics(scroller, 800, 1000, 200);
    Object.defineProperty(scroller, 'scrollHeight', { configurable: true, value: 1200 });
    rerender(
      <ChatView
        model={chatViewModel({ ...base, history: { status: 'ready', messages: [msg('a1'), msg('a2'), msg('a3')] } })}
        actions={NOOP}
      />,
    );
    expect(scroller.scrollTop).toBe(1200);
  });

  it('keeps the newest row visible across a smaller viewport and wrapping without pulling a reader down', () => {
    const observers = new Map<Element, () => void>();
    vi.stubGlobal('ResizeObserver', class {
      readonly notify: () => void;
      constructor(notify: () => void) { this.notify = notify; }
      observe(element: Element) { observers.set(element, this.notify); }
      disconnect() {
        for (const [element, handler] of observers) {
          if (handler === this.notify) observers.delete(element);
        }
      }
    });
    try {
      const model = chatViewModel({
        subject: SUBJECT_A, now: NOW,
        history: { status: 'ready', messages: [msg('a1'), msg('a2')] },
      });
      const { container, unmount } = render(<ChatView model={model} actions={NOOP} />);
      const stream = streamNode(container);
      const list = within(stream).getByRole('list', { name: '消息' });
      scrollMetrics(stream, 600, 1000, 400);
      Object.defineProperty(stream, 'clientHeight', { configurable: true, value: 200 });
      observers.get(stream)?.();
      expect(stream.scrollTop).toBe(1000);

      scrollMetrics(stream, 600, 1000, 400);
      scrollMetrics(stream, 670, 1000, 200);
      observers.get(stream)?.();
      expect(stream.scrollTop).toBe(1000);

      scrollMetrics(stream, 600, 1000, 400);
      scrollMetrics(stream, 450, 1000, 200);
      observers.get(stream)?.();
      expect(stream.scrollTop).toBe(450);

      scrollMetrics(stream, 800);
      Object.defineProperty(stream, 'scrollHeight', { configurable: true, value: 1200 });
      observers.get(list)?.();
      expect(stream.scrollTop).toBe(1200);

      scrollMetrics(stream, 120, 1200, 200);
      observers.get(stream)?.();
      observers.get(list)?.();
      expect(stream.scrollTop).toBe(120);
      unmount();
      expect(observers.size).toBe(0);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('opens the object panel from the subject pill and closes it from ObjectPanelFrame', async () => {
    const user = userEvent.setup();
    function PanelShell() {
      const [open, setOpen] = useState(false);
      return (
        <>
          <ChatView
            model={chatViewModel({ subject: SUBJECT_A, now: NOW, history: { status: 'ready', messages: [] } })}
            actions={{ ...NOOP, onOpenPanel: () => setOpen(true) }}
          />
          {open && (
            <ObjectPanelFrame title="研究者" onClose={() => setOpen(false)}>
              <p>面板内容</p>
            </ObjectPanelFrame>
          )}
        </>
      );
    }
    render(<PanelShell />);

    await user.click(screen.getByRole('button', { name: '打开对象面板' }));
    const panel = screen.getByRole('complementary', { name: '研究者' });
    expect(within(panel).getByText('面板内容')).toBeVisible();

    await user.click(within(panel).getByRole('button', { name: '关闭面板' }));
    expect(screen.queryByRole('complementary', { name: '研究者' })).not.toBeInTheDocument();
  });

  it('displays the target displayName instead of repeating the raw agent URI in recents and chat header', async () => {
    const address = 'agent:owner:node:squire';
    const doc = 'c.squireaaaaaaaaaaaaaaaaaaaa';
    const caps = makeCapabilities({
      entries: [{ documentId: doc, conversationId: 'dc.squire', peer: address, lastMessageAtMs: NOW }],
      targets: [{ targetKind: 'agent', targetUri: address, actor: address, deliverable: true, agentId: 'a.squireaaaaaaaaaaaaaaaaaaaa', displayName: 'Squire' }],
    });
    render(
      <>
        <ConnectedRecents capabilities={caps} ports={{ avatar: {} }} selectedId={doc} onOpen={vi.fn()} />
        <ConnectedHarness capabilities={caps} route={{ conversationId: doc }} />
      </>,
    );

    const nav = await screen.findByRole('navigation', { name: '最近对话' });
    expect(within(nav).getByText('Squire')).toBeVisible();
    expect(within(nav).queryByText(address)).not.toBeInTheDocument();
    expect(await screen.findByRole('heading', { level: 1, name: 'Squire' })).toBeInTheDocument();
    expect(screen.queryByText(address)).not.toBeInTheDocument();
  });

  it('renders pending, failed, and unknown delivery labels on user messages and omits sent', () => {
    const model = chatViewModel({
      subject: SUBJECT_A,
      now: NOW,
      history: {
        status: 'ready',
        messages: [
          { id: 'u-pending', targetId: AGENT_A_URI, author: 'user', text: '发送中消息', delivery: 'pending' },
          { id: 'u-failed', targetId: AGENT_A_URI, author: 'user', text: '失败消息', delivery: 'failed' },
          { id: 'u-unknown', targetId: AGENT_A_URI, author: 'user', text: '未知消息', delivery: 'unknown' },
          { id: 'u-sent', targetId: AGENT_A_URI, author: 'user', text: '已送达消息', delivery: 'sent' },
          { id: 'r-reply', targetId: AGENT_A_URI, author: 'assistant', text: '回答', delivery: 'failed' },
        ],
      },
    });
    const { container } = render(<ChatView model={model} actions={NOOP} />);

    expect(within(container.querySelector('[data-message-id="u-pending"]')!).getByText('发送中…')).toBeVisible();
    expect(within(container.querySelector('[data-message-id="u-failed"]')!).getByRole('alert')).toHaveTextContent('发送失败');
    const unknown = within(container).getByText('待核对');
    expect(unknown).toBeVisible();
    expect(unknown).toHaveAttribute('role', 'status');
    expect(container.querySelector('[data-message-id="u-unknown"]')).toBeNull();
    expect(within(container).queryByText('未知消息')).toBeNull();
    expect(container.querySelector('[data-message-id="u-sent"] .chat-message__delivery')).toBeNull();
    expect(container.querySelector('[data-message-id="r-reply"] .chat-message__delivery')).toBeNull();
  });

  it('renders the shell back button before the subject pill inside the chat header', () => {
    const onBack = vi.fn();
    const { container } = render(
      <ShellLayoutContext.Provider value={{ compact: false, back: onBack, backLabel: '返回对话' }}>
        <ChatView
          model={chatViewModel({ subject: SUBJECT_A, now: NOW, history: { status: 'ready', messages: [] } })}
          actions={{ ...NOOP, onOpenPanel: vi.fn() }}
        />
      </ShellLayoutContext.Provider>,
    );
    const page = container.querySelector<HTMLElement>('[data-page="chat"]')!;
    const header = page.querySelector<HTMLElement>('.chat-view__head')!;
    const back = within(header).getByRole('button', { name: '返回对话' });
    const panelTrigger = within(header).getByRole('button', { name: '打开对象面板' });
    expect(back.compareDocumentPosition(panelTrigger) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});
