/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Unavailable capabilities and refused calls on the one `ChatView` driven by `useChatController` and
 *   `ConnectedRecents`: absent ports draw no composer or recents list; refused sends, load-more reads, and
 *   reopen reads raise warning toasts (`${subject}暂不可用。`) with `method · CODE` as notice source while keeping
 *   controls operable and without inline failure claims; failed or refused target-directory reads show a failure
 *   with a retry button rather than an empty state; deleted legacy chat symbols stay absent from `gui/src`.
 * - jsdom evidence with hand-written ports only; it proves neither a real daemon nor a browser.
 */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useReducer, type ReactNode } from 'react';
import { PageAvailabilityProvider } from '../../src/app/page-availability';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { MethodRefusedError, type MethodAccess } from '../../src/client';
import { NotificationsProvider } from '../../src/components/notifications';
import { ToastHost } from '../../src/components/ToastHost';
import { createFixtureState } from '../../src/dev/fixtures/fixture-state';
import { ChatView, ConnectedRecents, useChatController } from '../../src/features/chat';
import {
  ConnectedChatController,
  createChatSendApi,
  type ChatSendStorage,
  type MessageReadApi,
} from '../../src/features/chat-channels';
import { ChatRefusalHint } from '../../src/features/org';
import { OrgDomainProvider } from '../../src/features/org/impl/domain/context';
import { appReducer } from '../../src/state/appReducer';
import type { GuiPage } from '../../src/state/gui-view-model';
import type { ChatRoute } from '../../src/state/routes';
import { DEMO_BASELINE } from '../support/demo-baseline';
import { expectUnavailableToast } from '../support/notify-harness';
import { buildOrgDevPreview } from '../support/org-scenarios';

const TARGET = 'agent:owner:node:worker';
const DOC_C1 = 'c.c1';
const SRC = resolve(import.meta.dirname, '../../src');

function NotifyShell({ children }: { readonly children: ReactNode }) {
  const [state, dispatch] = useReducer(appReducer, undefined, () => createFixtureState(DEMO_BASELINE));
  return <NotificationsProvider dispatch={dispatch}>
    {children}
    <ToastHost notices={state.notices} dispatch={dispatch} />
    <output data-notice-sources={state.notices.map((notice) => notice.source ?? '').join('|')} />
  </NotificationsProvider>;
}

function expectNoticeSource(source: string): void {
  const recorded = document.querySelector('output[data-notice-sources]')!.getAttribute('data-notice-sources')!.split('|');
  expect(recorded[recorded.length - 1]).toBe(source);
}

const refusing = (code = 'METHOD_NOT_FOUND'): MethodAccess => () => ({
  available: false, code, reason: '目录没有声明该方法。',
});

function memoryStorage(): ChatSendStorage {
  const values = new Map<string, string>();
  return {
    getItem: name => values.get(name) ?? null,
    setItem(name, value) { values.set(name, value); },
    removeItem(name) { values.delete(name); },
  };
}

function sendPort() {
  const calls: unknown[] = [];
  return {
    calls,
    port: {
      async send(params: unknown) { calls.push(params); return {}; },
      async keyLookup() { return { status: 'unknown', reason: 'not-found' }; },
    },
  };
}

const read: MessageReadApi = {
  query: async view => view === 'outbox'
    ? [{ messageId: 'm1', conversationId: 'c1', sender: 'user:owner', recipient: TARGET }] : [],
  history: async () => ({ entries: [], nextCursor: null, pageCompleteness: 'complete' }),
  lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  conversations: async () => ({ entries: [{ documentId: DOC_C1, conversationId: 'c1', peer: TARGET, lastMessageAtMs: 1 }], nextCursor: null }),
};

function connected(overrides: Partial<GuiCapabilities> = {}): GuiCapabilities {
  return {
    ...createWebGuiCapabilities(),
    messageRead: read,
    chatTargets: async () => [{ targetKind: 'agent', targetUri: TARGET, deliverable: true, actor: TARGET, displayName: 'worker' }],
    ...overrides,
  } as GuiCapabilities;
}

function Harness({
  capabilities,
  route,
}: {
  readonly capabilities: GuiCapabilities;
  readonly route: Pick<ChatRoute, 'conversationId' | 'targetUri'>;
}) {
  const chat = useChatController({ capabilities, route, navigate: () => {} });
  return <ChatView {...chat} />;
}

describe('connected chat view without a send port', () => {
  it('renders no composer and no unavailable copy', async () => {
    render(<Harness capabilities={connected()} route={{ conversationId: DOC_C1 }} />);
    expect(await screen.findByText('还没有消息')).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '发送' })).not.toBeInTheDocument();
    expect(screen.getByText('当前连接不能发消息，只能查看。')).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/暂不可用/);
  });

  it('renders no composer when the trusted session actor is absent', async () => {
    const caps = connected({ chatSend: createChatSendApi(sendPort().port, { storage: memoryStorage() }) });
    render(<Harness capabilities={caps} route={{ conversationId: DOC_C1 }} />);
    expect(await screen.findByText('还没有消息')).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '发送' })).not.toBeInTheDocument();
    expect(screen.getByText('当前连接不能发消息，只能查看。')).toBeInTheDocument();
  });

  it('renders no recents and shows only the landing notice when the message read port is absent', () => {
    const bare = createWebGuiCapabilities();
    const recentsBare = render(<ConnectedRecents capabilities={bare} selectedId={null} onOpen={vi.fn()} />);
    expect(recentsBare.container).toBeEmptyDOMElement();
    recentsBare.unmount();

    const noRead = connected({ messageRead: undefined });
    const view = render(<>
      <ConnectedRecents capabilities={noRead} selectedId={null} onOpen={vi.fn()} />
      <Harness capabilities={noRead} route={{}} />
    </>);
    expect(view.container.querySelector('[data-page="chat"]')).toHaveAttribute('data-chat-status', 'landing');
    expect(screen.getByText('当前连接不能读取对话。')).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
  });
});

describe('refused message.send', () => {
  it('keeps the composer operable and reports through a notification on the connected view', async () => {
    const { calls, port } = sendPort();
    const chatSend = createChatSendApi(port, { storage: memoryStorage(), access: refusing() });
    const caps = connected({ chatSend, chatSession: { actor: 'user:owner', generation: 'one' } });
    render(<NotifyShell><Harness capabilities={caps} route={{ conversationId: DOC_C1 }} /></NotifyShell>);
    const input = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: 'hello' } });
    const sendButton = screen.getByRole('button', { name: '发送' });
    expect(sendButton).toBeEnabled();
    fireEvent.click(sendButton);

    await waitFor(() => expectUnavailableToast('发送消息暂不可用。'));
    expect(calls).toEqual([]);
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('hello');
    expect(screen.getByRole('textbox', { name: '发消息' })).toBeEnabled();
    expect(screen.getByRole('button', { name: '发送' })).toBeEnabled();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(document.querySelector('[data-page="chat"]')!.textContent).not.toMatch(/失败|暂不可用/);
    expectNoticeSource('message.send · METHOD_NOT_FOUND');
  });

  it('reports WRITE_METHOD_UNVERIFIED through a notification and keeps the composer operable', async () => {
    const { calls, port } = sendPort();
    const chatSend = createChatSendApi(port, { storage: memoryStorage(), access: refusing('WRITE_METHOD_UNVERIFIED') });
    const caps = connected({ chatSend, chatSession: { actor: 'user:owner', generation: 'one' } });
    render(<NotifyShell><Harness capabilities={caps} route={{ conversationId: DOC_C1 }} /></NotifyShell>);
    fireEvent.change(await screen.findByRole('textbox', { name: '发消息' }), { target: { value: 'hello' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));

    await waitFor(() => expectUnavailableToast('发送消息暂不可用。'));
    expect(calls).toEqual([]);
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('hello');
    expect(screen.getByRole('button', { name: '发送' })).toBeEnabled();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expectNoticeSource('message.send · WRITE_METHOD_UNVERIFIED');
  });

  it('classifies a transport refusal before dispatch the same way', async () => {
    const api = createChatSendApi({
      async send() { throw new MethodRefusedError('message.send', 'METHOD_NOT_CALLABLE'); },
      async keyLookup() { return {}; },
    }, { storage: memoryStorage() });
    await expect(api.send({ to: [TARGET], message: 'hello', conversationId: 'c1' })).resolves.toEqual({
      status: 'not-started', reason: 'method-refused', code: 'METHOD_NOT_CALLABLE', source: 'message.send',
    });
    expect(api.pendingOperationKey()).toBeNull();
  });
});

describe('chat view without a send port', () => {
  it('renders no send form when no send port is supplied', () => {
    const view = render(<Harness capabilities={createWebGuiCapabilities()} route={{}} />);
    expect(view.container.querySelector('form')).toBeNull();
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '发送' })).not.toBeInTheDocument();
  });
});

const historyEntry = {
  kind: 'message' as const, messageId: 'msg-1', conversationId: 'c1', from: 'user:owner', to: TARGET,
  intent: 'request' as const, createdAtMs: 1000, message: 'hello', origin: {},
};

const sessionsApi = (overrides: Partial<MessageReadApi> = {}): MessageReadApi => ({
  ...read,
  conversations: async () => ({ entries: [{ documentId: DOC_C1, conversationId: 'c1', peer: TARGET, lastMessageAtMs: 1 }], nextCursor: null }),
  history: async () => ({ entries: [historyEntry], nextCursor: null }),
  ...overrides,
});

describe('read-only chat view', () => {
  it('renders no form, no disabled control and no manage button', async () => {
    render(<Harness capabilities={connected({ messageRead: sessionsApi() })} route={{ conversationId: DOC_C1 }} />);
    expect(await screen.findByText('hello')).toBeInTheDocument();
    const root = document.querySelector('[data-page="chat"]')!;
    expect(root.querySelector('form')).toBeNull();
    expect(root.querySelector('input, textarea')).toBeNull();
    expect(root.querySelectorAll('[disabled]')).toHaveLength(0);
    expect(screen.queryByRole('button', { name: '管理 Agent' })).not.toBeInTheDocument();
    expect(root.textContent).not.toMatch(/暂不可用|暂不可管理/);
  });

  it('renders no directory placeholder without an agents port', async () => {
    const caps: GuiCapabilities = { ...createWebGuiCapabilities(), messageRead: sessionsApi() };
    render(<>
      <ConnectedRecents capabilities={caps} selectedId={null} onOpen={vi.fn()} />
      <Harness capabilities={caps} route={{}} />
    </>);
    expect(await screen.findByText('选择一个对话')).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('Agent 目录暂不可用');
  });

  it('renders no conversation-directory error when its read is refused', async () => {
    const caps = connected({
      messageRead: sessionsApi({
        conversations: async () => { throw new MethodRefusedError('conversations.list', 'METHOD_NOT_FOUND'); },
      }),
    });
    render(<>
      <ConnectedRecents capabilities={caps} selectedId={null} onOpen={vi.fn()} />
      <Harness capabilities={caps} route={{}} />
    </>);
    expect(await screen.findByText('选择一个对话')).toBeInTheDocument();
    expect(screen.queryByText(/历史会话目录|会话目录读取失败/)).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.queryByText('暂无历史会话')).not.toBeInTheDocument();
  });

  it('reports a refused load-more read through a notification and keeps the control', async () => {
    const refused = new MethodRefusedError('conversations.history', 'METHOD_NOT_FOUND');
    const caps = connected({
      messageRead: sessionsApi({
        history: async (_id, cursor) => {
          if (cursor) throw refused;
          return { entries: [historyEntry], nextCursor: 'next' };
        },
      }),
    });
    render(<NotifyShell><Harness capabilities={caps} route={{ conversationId: DOC_C1 }} /></NotifyShell>);
    fireEvent.click(await screen.findByRole('button', { name: '加载更多消息' }));
    await waitFor(() => expectUnavailableToast('读取消息暂不可用。'));
    expect(screen.getByText('hello')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '加载更多消息' })).toBeEnabled();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expectNoticeSource('conversations.history · METHOD_NOT_FOUND');
  });

  it('mounts no recents list without a message read port', () => {
    const view = render(<ConnectedRecents capabilities={createWebGuiCapabilities()} selectedId={null} onOpen={vi.fn()} />);
    expect(view.container).toBeEmptyDOMElement();
  });
});

describe('connected chat controller refusals', () => {
  const row = { targetKind: 'agent', targetUri: TARGET, deliverable: true, actor: TARGET, status: 'online' };

  it('reports a refused history read through reportUnavailable and leaves the previous state untouched', async () => {
    const reports: unknown[] = [];
    const refused = new MethodRefusedError('conversations.history', 'METHOD_NOT_FOUND');
    let refuse = false;
    const controller = new ConnectedChatController({
      targets: async () => [row],
      query: async () => [{ messageId: 'm', conversationId: 'c1', from: 'user:owner', to: TARGET, createdAtMs: 1 }],
      conversations: read.conversations,
      history: async () => {
        if (refuse) throw refused;
        return { entries: [historyEntry], nextCursor: 'next' };
      },
      identity: 'user:owner',
      reportUnavailable: (subject, detail) => { reports.push([subject, detail]); },
    });
    await controller.start();
    controller.select(TARGET);
    await act(async () => { await Promise.resolve(); });
    const loaded = controller.getSnapshot().entries[TARGET];
    expect(loaded).toMatchObject({ conversationId: 'c1', historyStatus: 'ready', nextCursor: 'next' });
    expect(loaded.messages).toHaveLength(1);
    expect(reports).toEqual([]);

    refuse = true;
    controller.select(TARGET);
    await act(async () => { await Promise.resolve(); });
    expect(reports).toEqual([['读取消息', { code: 'METHOD_NOT_FOUND', source: 'conversations.history' }]]);
    expect(controller.getSnapshot().entries[TARGET]).toEqual(loaded);
  });

  it('marks a first history read that is refused as unread without a message list or an error', async () => {
    const reports: unknown[] = [];
    const controller = new ConnectedChatController({
      targets: async () => [row],
      query: async () => [{ messageId: 'm', conversationId: 'c1', from: 'user:owner', to: TARGET, createdAtMs: 1 }],
      conversations: read.conversations,
      history: async () => { throw new MethodRefusedError('conversations.history', 'METHOD_NOT_FOUND'); },
      identity: 'user:owner',
      reportUnavailable: (subject, detail) => { reports.push([subject, detail]); },
    });
    await controller.start();
    controller.select(TARGET);
    await act(async () => { await Promise.resolve(); });
    expect(reports).toHaveLength(1);
    expect(controller.getSnapshot().entries[TARGET]).toMatchObject({
      conversationId: 'c1', historyStatus: 'unread', messages: [], historyError: undefined,
    });
  });

  it('does not write a notice for refused auto discovery reads', async () => {
    const controller = new ConnectedChatController({
      targets: async () => [row],
      query: async () => { throw new MethodRefusedError('message.query', 'METHOD_NOT_FOUND'); },
      conversations: async () => { throw new MethodRefusedError('conversations.list', 'METHOD_NOT_FOUND'); },
      identity: 'user:owner',
    });
    await controller.start();
    expect(controller.getSnapshot()).toMatchObject({ status: 'ready', notice: undefined, conversationsUnknown: true });
  });

  it('without a message.query port reads the directory alone and ends as a refused discovery read would', async () => {
    const controller = new ConnectedChatController({
      conversations: read.conversations,
      history: read.history,
      identity: 'user:owner',
    });
    await controller.start();
    expect(controller.getSnapshot()).toMatchObject({ status: 'ready', notice: undefined, conversationsUnknown: true });
    expect(controller.getSnapshot().sessions.map(session => session.conversationId)).toEqual(['c1']);
  });
});

describe('the shared chat reader under a catalog without message.query (#569 mobile guard)', () => {
  it('never asks message.query, so a mobile catalog sees only its whitelisted reads', async () => {
    const asked: string[] = [];
    const spyRead: MessageReadApi = {
      ...read,
      query: async view => { asked.push(`query:${view}`); return read.query(view); },
      conversations: async (cursor, kinds) => { asked.push('conversations'); return read.conversations(cursor, kinds); },
    };
    const mobileAccess: MethodAccess = method => method === 'message.query'
      ? { available: false, code: 'METHOD_NOT_FOUND', reason: '目录没有声明该方法。' }
      : { available: true };
    render(<ConnectedRecents capabilities={connected({ messageRead: spyRead, chatTargets: undefined, methodAccess: mobileAccess })}
      selectedId={null} onOpen={vi.fn()} />);
    await waitFor(() => expect(asked).toContain('conversations'));
    expect(asked.filter(call => call.startsWith('query:'))).toEqual([]);
  });
});

describe('refused history read on the connected view', () => {
  const refused = new MethodRefusedError('conversations.history', 'METHOD_NOT_FOUND');
  const query = async (view: 'inbox' | 'outbox') => view === 'outbox'
    ? [{ messageId: 'm1', conversationId: 'c1', from: 'user:owner', to: TARGET, createdAtMs: 1 }] : [];

  it('raises one notification, keeps the loaded messages and shows no inline line on reopen', async () => {
    let refuse = false;
    const messageRead: MessageReadApi = {
      ...read,
      query,
      history: async () => {
        if (refuse) throw refused;
        return { entries: [historyEntry], nextCursor: null, pageCompleteness: 'complete' };
      },
    };
    const caps = connected({ messageRead });
    const view = render(<NotifyShell><Harness capabilities={caps} route={{ conversationId: DOC_C1 }} /></NotifyShell>);
    expect(await screen.findByText('hello')).toBeInTheDocument();
    expect(document.querySelector('.toast-host .toast')).toBeNull();

    refuse = true;
    view.rerender(<NotifyShell><Harness capabilities={caps} route={{}} /></NotifyShell>);
    expect(await screen.findByText('选择一个对话')).toBeInTheDocument();
    view.rerender(<NotifyShell><Harness capabilities={caps} route={{ conversationId: DOC_C1 }} /></NotifyShell>);

    await waitFor(() => expectUnavailableToast('读取消息暂不可用。'));
    expect(await screen.findByText('hello')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    const root = document.querySelector('[data-page="chat"]')!;
    expect(root.textContent).not.toMatch(/尚未确认|暂无消息|还没有会话|读取失败|暂不可用/);
    expectNoticeSource('conversations.history · METHOD_NOT_FOUND');
  });

  it('raises one notification and makes no empty or missing conversation claim on a refused first read', async () => {
    const caps = connected({
      messageRead: { ...read, query, history: async () => { throw refused; } },
      chatSend: createChatSendApi(sendPort().port, { storage: memoryStorage() }),
      chatSession: { actor: 'user:owner', generation: 'one' },
    });
    render(<NotifyShell><Harness capabilities={caps} route={{ conversationId: DOC_C1 }} /></NotifyShell>);
    expect(await screen.findByText('读取消息暂不可用。')).toBeInTheDocument();
    expect(document.querySelector('output[data-notice-sources]')).toHaveAttribute('data-notice-sources', 'conversations.history · METHOD_NOT_FOUND');
    expect(screen.getByText('对话历史尚未确认。')).toBeInTheDocument();
    expect(document.querySelector('[data-page="chat"]')).not.toHaveTextContent(/还没有消息|暂无消息|还没有会话|找不到对话/);
    expect(screen.getByRole('textbox', { name: '发消息' })).toBeEnabled();
  });
});

describe('refused and failed start-up reads on the connected view', () => {
  const sendable = (): Partial<GuiCapabilities> => ({
    chatSend: createChatSendApi(sendPort().port, { storage: memoryStorage() }),
    chatSession: { actor: 'user:owner', generation: 'one' },
  });
  const empty: MessageReadApi = { ...read, query: async () => [], conversations: async () => ({ entries: [], nextCursor: null }) };

  it('invites a first message when discovery succeeded and found nothing', async () => {
    const caps = connected({ ...sendable(), messageRead: empty });
    render(<Harness capabilities={caps} route={{ targetUri: TARGET }} />);
    expect(await screen.findByText('今天想和 worker 做点什么？')).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: '发消息' })).toBeEnabled();
  });

  it.each([
    ['message.query', 'query'],
    ['conversations.list', 'conversations'],
  ] as const)('shows the target without a conversation claim when %s is refused', async (method, field) => {
    const refuse = vi.fn(async () => { throw new MethodRefusedError(method, 'METHOD_NOT_FOUND'); });
    const caps = connected({ ...sendable(), messageRead: { ...empty, [field]: refuse } });
    render(<Harness capabilities={caps} route={{ targetUri: TARGET }} />);
    expect(await screen.findByText('对话历史尚未确认。')).toBeInTheDocument();
    expect(refuse).toHaveBeenCalled();
    expect(screen.getByRole('heading', { name: 'worker' })).toBeInTheDocument();
    expect(document.querySelector('[data-page="chat"]')).not.toHaveTextContent(/今天想和|还没有消息|暂无消息|还没有会话|找不到对话/);
    expect(screen.getByRole('textbox', { name: '发消息' })).toBeEnabled();
  });

  it('keeps a dispatched failure of the target read as a failure with a retry, not an empty directory', async () => {
    let calls = 0;
    const caps = connected({
      chatTargets: async () => {
        calls += 1;
        if (calls === 1) throw new Error('offline');
        return [{ targetKind: 'agent', targetUri: TARGET, deliverable: true, actor: TARGET, displayName: 'worker' }];
      },
    });
    render(<>
      <ConnectedRecents capabilities={caps} selectedId={null} onOpen={vi.fn()} />
      <Harness capabilities={caps} route={{ targetUri: TARGET }} />
    </>);
    expect(await screen.findAllByText('聊天对象读取失败：offline')).toHaveLength(2);
    expect(screen.queryByText('还没有对话')).not.toBeInTheDocument();
    expect(screen.queryByText('还没有消息')).not.toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: '重试' })[0]);
    expect(await screen.findByRole('heading', { name: 'worker' })).toBeInTheDocument();
    expect(screen.queryByText('聊天对象读取失败：offline')).not.toBeInTheDocument();
  });

  it('shows a refused target read that reached the controller as a failure, never as an empty directory', async () => {
    const caps = connected({
      chatTargets: async () => {
        throw new MethodRefusedError('targets', 'METHOD_NOT_FOUND');
      },
    });
    render(<>
      <ConnectedRecents capabilities={caps} selectedId={null} onOpen={vi.fn()} />
      <Harness capabilities={caps} route={{ targetUri: TARGET }} />
    </>);
    expect(await screen.findAllByText(/聊天对象读取失败/)).toHaveLength(2);
    expect(screen.getAllByRole('button', { name: '重试' })).toHaveLength(2);
    expect(screen.queryByText('还没有对话')).not.toBeInTheDocument();
    expect(screen.queryByText('还没有消息')).not.toBeInTheDocument();
  });
});

describe('chat entry points into hidden pages', () => {
  it('offers the refusal fixes only for pages that are available', () => {
    const preview = buildOrgDevPreview('owner', { latencyMs: 0 })!;
    const hint = (hiddenPages?: ReadonlySet<GuiPage>) => <PageAvailabilityProvider hiddenPages={hiddenPages ?? new Set<GuiPage>()}>
      <OrgDomainProvider source={preview.source}>
        <ChatRefusalHint messageId="org-chat-squire-2" targetId="agent-squire" dispatch={() => undefined} />
      </OrgDomainProvider>
    </PageAvailabilityProvider>;
    const all = render(hint());
    expect(document.querySelectorAll('.org-actions button').length).toBeGreaterThan(0);
    all.unmount();
    render(hint(new Set<GuiPage>(['contacts', 'org'])));
    expect(document.querySelector('.org-refusal')).not.toBeNull();
    expect(document.querySelectorAll('.org-actions button')).toHaveLength(0);
  });
});

describe('deleted chat copy and code', () => {
  function sources(dir: string): string[] {
    return readdirSync(dir).flatMap(name => {
      const path = join(dir, name);
      return statSync(path).isDirectory() ? sources(path) : /\.(ts|tsx|css)$/.test(name) ? [path] : [];
    });
  }
  it.each([
    'AdapterStatusSection',
    'createAdapterStatusApi',
    'CHANNEL_STATES',
    'adapterStatus?:',
    'CHAT_INTERFACE_UNAVAILABLE',
    'CONNECTED_CHAT_SEND_UNAVAILABLE',
    'CONNECTED_CHAT_SESSION_UNCONFIRMED',
    'sendUnavailableReason',
    'ConversationDirectoryUnavailableError',
    'chat-composer-readonly',
    'chat-readonly-note',
    'ChatMessages',
    'composer-wrap',
  ])('has no reference to %s in src', symbol => {
    const hits = sources(SRC).filter(path => readFileSync(path, 'utf8').includes(symbol));
    expect(hits).toEqual([]);
  });
});
