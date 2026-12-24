/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Direct-chat history reading on the one `ChatView` driven by `useChatController` and `ConnectedRecents`:
 *   unlisted directory targets are never shown in recents and open only via explicit route without reading history;
 *   discovered conversations read their `c.` document, poll for replies without duplicating rows, fence late
 *   responses across conversation switches, surface failed reads with a retry button without inventing messages,
 *   and allow starting a first message when no conversation exists yet.
 * - jsdom evidence with hand-written ports only; it proves neither a real daemon nor a browser.
 */
import { useState } from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { ChatView, ConnectedRecents, useChatController } from '../../src/features/chat';
import type { MessageReadApi } from '../../src/features/chat-channels';
import type { ChatRoute, GuiRoute, ObjectPanelSubject } from '../../src/state/routes';

const TARGET = 'agent:owner:node:one';
const TARGET_TWO = 'agent:owner:node:two';
const AGENT_ID = 'a.oneaaaaaaaaaaaaaaaaaaaaaaa';

const row = (id: string, at: number) => ({
  messageId: `directory-${id}`, conversationId: id,
  sender: 'user:owner', recipient: `agent:owner:node:${id}`, createdAtMs: at,
});

const entry = (id: string, message: string) => ({
  kind: 'message' as const, messageId: message,
  conversationId: id, from: 'user:owner', to: `agent:owner:node:${id}`, intent: 'request' as const,
  createdAtMs: 1000, message, origin: {},
});

const heads = (...ids: string[]) => async () => ({
  entries: ids.map((id, index) => ({
    documentId: `c.${id}`, conversationId: id, peer: `agent:owner:node:${id}`, lastMessageAtMs: 2000 - index,
  })),
  nextCursor: null,
});

function capabilities(read: MessageReadApi, targets = [TARGET], withAgentId = false): GuiCapabilities {
  return {
    ...createWebGuiCapabilities(),
    messageRead: read,
    chatTargets: async () => targets.map(targetUri => ({
      targetKind: 'agent', targetUri, deliverable: true, actor: targetUri, status: 'online', displayName: targetUri.split(':').at(-1),
      ...(withAgentId && targetUri === TARGET ? { agentId: AGENT_ID } : {}),
    })),
    chatSession: { actor: 'user:owner', generation: 'one' },
  };
}

function ChatHarness({
  capabilities: caps,
  route,
  navigate = () => {},
  openPanel,
}: {
  readonly capabilities: GuiCapabilities;
  readonly route: Pick<ChatRoute, 'conversationId' | 'targetUri'>;
  readonly navigate?: (next: GuiRoute) => void;
  readonly openPanel?: (subject: ObjectPanelSubject) => void;
}) {
  const chat = useChatController({ capabilities: caps, route, navigate, openPanel });
  return <ChatView {...chat} />;
}

function WorkspaceHarness({
  capabilities: caps,
  initialRoute = {},
  openPanel,
}: {
  readonly capabilities: GuiCapabilities;
  readonly initialRoute?: Pick<ChatRoute, 'conversationId' | 'targetUri'>;
  readonly openPanel?: (subject: ObjectPanelSubject) => void;
}) {
  const [route, setRoute] = useState<Pick<ChatRoute, 'conversationId' | 'targetUri'>>(initialRoute);
  return <>
    <ConnectedRecents
      capabilities={caps}
      selectedId={route.conversationId ?? null}
      onOpen={conversationId => setRoute({ conversationId })}
    />
    <ChatHarness
      capabilities={caps}
      route={route}
      navigate={next => {
        if (next.page === 'chat') setRoute({ conversationId: next.conversationId, targetUri: next.targetUri });
      }}
      openPanel={openPanel}
    />
  </>;
}

it('opens a directory Agent only via an explicit target route without listing unopened agents or reading history', async () => {
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({ entries: [], nextCursor: null }),
    history: vi.fn(async () => ({ entries: [], nextCursor: null })),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  const caps = capabilities(read, [TARGET, 'agent:owner:node:unopened']);
  const view = render(<>
    <ConnectedRecents capabilities={caps} selectedId={null} onOpen={vi.fn()} />
    <ChatHarness capabilities={caps} route={{}} />
  </>);
  expect(await screen.findByText('还没有对话')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /one|unopened/ })).toBeNull();
  view.rerender(<>
    <ConnectedRecents capabilities={caps} selectedId={null} onOpen={vi.fn()} />
    <ChatHarness capabilities={caps} route={{ targetUri: TARGET }} />
  </>);
  expect(await screen.findByRole('heading', { name: 'one' })).toBeInTheDocument();
  expect(screen.queryByText(/unopened/)).toBeNull();
  view.rerender(<>
    <ConnectedRecents capabilities={caps} selectedId={null} onOpen={vi.fn()} />
    <ChatHarness capabilities={caps} route={{}} />
  </>);
  expect(await screen.findByText('选择一个对话')).toBeInTheDocument();
  view.rerender(<>
    <ConnectedRecents capabilities={caps} selectedId={null} onOpen={vi.fn()} />
    <ChatHarness capabilities={caps} route={{ targetUri: TARGET }} />
  </>);
  expect(await screen.findByRole('heading', { name: 'one' })).toBeInTheDocument();
  expect(read.history).not.toHaveBeenCalled();
});

it('settles an unlisted organization member without reusing the previous Agent or reading its history', async () => {
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({ entries: [], nextCursor: null }),
    history: vi.fn(async () => ({ entries: [], nextCursor: null })),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  const caps = capabilities(read);
  const view = render(<ChatHarness capabilities={caps} route={{ targetUri: TARGET }} />);
  expect(await screen.findByRole('heading', { name: 'one' })).toBeInTheDocument();
  view.rerender(<ChatHarness capabilities={caps} route={{ targetUri: 'user:teammate' }} />);
  expect(await screen.findByText('当前无法给这位成员发私信。')).toBeInTheDocument();
  expect(screen.queryByText('正在读取消息')).toBeNull();
  expect(screen.queryByRole('textbox')).toBeNull();
  expect(screen.queryByRole('heading', { name: 'one' })).toBeNull();
  expect(read.history).not.toHaveBeenCalled();
});

it('lets a user reload a missing target and opens only that address once available', async () => {
  const targets = [TARGET];
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({ entries: [], nextCursor: null }),
    history: vi.fn(async () => ({ entries: [], nextCursor: null })),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  render(<ChatHarness capabilities={capabilities(read, targets)} route={{ targetUri: TARGET_TWO }} />);
  expect(await screen.findByText('没有找到可对话的对象。')).toBeInTheDocument();
  targets.push(TARGET_TWO);
  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  expect(await screen.findByRole('heading', { name: 'two' })).toBeInTheDocument();
  expect(screen.queryByRole('heading', { name: 'one' })).toBeNull();
  expect(read.history).not.toHaveBeenCalled();
});

it('stays idle without a subscription and reads immediately on foreground resume', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] });
  try {
    const calls: Array<[string, string | undefined]> = [];
    const api: MessageReadApi = {
      query: async view => view === 'inbox' ? [row('one', 2000)] : [],
      history: async (id, cursor) => {
        calls.push([id, cursor]);
        return { entries: [entry(id, 'newer')], nextCursor: null };
      },
      conversations: heads('one'),
      lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
    };
    render(<WorkspaceHarness capabilities={capabilities(api)} />);
    await act(() => vi.advanceTimersByTimeAsync(0));
    fireEvent.click(screen.getByRole('button', { name: /one/ }));
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(screen.getByText('newer')).toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(calls).toEqual([['c.one', undefined]]);
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
    fireEvent(document, new Event('visibilitychange'));
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')); });
    expect(calls).toEqual([['c.one', undefined], ['c.one', undefined]]);
    expect(screen.getByText('newer')).toBeInTheDocument();
  } finally {
    vi.useRealTimers();
  }
});

it('keeps the subject pill and object panel action in the conversation header without a legacy toolbar strip', async () => {
  const openPanel = vi.fn();
  const api: MessageReadApi = {
    query: async view => view === 'inbox' ? [row('one', 2000)] : [],
    history: async id => ({ entries: [entry(id, 'newer')], nextCursor: null }),
    conversations: heads('one'),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  const { container } = render(
    <WorkspaceHarness capabilities={capabilities(api, [TARGET], true)} initialRoute={{ conversationId: 'c.one' }} openPanel={openPanel} />,
  );
  expect(await screen.findByText('newer')).toBeInTheDocument();
  const heading = container.querySelector('.chat-view__head');
  expect(heading).not.toBeNull();
  const panelButton = within(heading as HTMLElement).getByRole('button', { name: '打开对象面板' });
  expect(panelButton).toBeVisible();
  fireEvent.click(panelButton);
  expect(openPanel).toHaveBeenCalledWith({ kind: 'agent', agentId: AGENT_ID });
  expect(container.querySelector('.chat-workspace__conversation-toolbar')).toBeNull();
  expect(container.querySelector('.chat-page-toolbar')).toBeNull();
});

it('shows a reply without refresh and retains the message already displayed', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] });
  try {
    let replied = false;
    const history = vi.fn(async (id: string) => ({
      entries: replied
        ? [entry(id, '你好'), { ...entry(id, '测试成功'), from: TARGET, createdAtMs: 2000 }]
        : [entry(id, '你好')],
      nextCursor: null,
    }));
    const api: MessageReadApi = {
      query: async () => [row('one', 2000)],
      history,
      conversations: heads('one'),
      lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
    };
    let notify: ((kind: 'history' | 'reset' | 'interrupted') => void) | undefined;
    const watchHistory = vi.fn((_id: string, callback: NonNullable<typeof notify>) => {
      notify = callback;
      return vi.fn();
    });
    render(<ChatHarness capabilities={{ ...capabilities(api), watchHistory }} route={{ conversationId: 'c.one' }} />);
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(screen.getByText('你好')).toBeVisible();
    expect(watchHistory).toHaveBeenCalledExactlyOnceWith('c.one', expect.any(Function));
    replied = true;
    await act(async () => { notify?.('history'); });
    expect(screen.getByText('测试成功')).toBeVisible();
    expect(screen.getAllByText('你好')).toHaveLength(1);
  } finally {
    vi.useRealTimers();
  }
});

it('ignores a late history response after selecting another target', async () => {
  let resolveFirst!: (page: Awaited<ReturnType<MessageReadApi['history']>>) => void;
  const api: MessageReadApi = {
    query: async view => view === 'inbox' ? [row('one', 2000), row('two', 1000)] : [],
    history: (id) => id === 'c.one'
      ? new Promise(resolve => { resolveFirst = resolve; })
      : Promise.resolve({ entries: [entry(id, 'second')], nextCursor: null }),
    conversations: heads('one', 'two'),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  render(<WorkspaceHarness capabilities={capabilities(api, [TARGET, TARGET_TWO])} />);
  fireEvent.click(await screen.findByRole('button', { name: /one/ }));
  fireEvent.click(screen.getByRole('button', { name: /two/ }));
  expect(await screen.findByText('second')).toBeInTheDocument();
  await act(async () => resolveFirst({ entries: [entry('one', 'late')], nextCursor: null }));
  expect(screen.queryByText('late')).not.toBeInTheDocument();
  expect(screen.getByText('second')).toBeInTheDocument();
});

it('reports a failed history read without inventing messages and retries on user retry', async () => {
  let attempts = 0;
  const api: MessageReadApi = {
    query: async view => view === 'inbox' ? [row('one', 2000)] : [],
    history: async (id) => {
      attempts += 1;
      if (attempts === 1) throw new Error('temporary read failure');
      return { entries: [entry(id, 'recovered')], nextCursor: null };
    },
    conversations: heads('one'),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  render(<ChatHarness capabilities={capabilities(api)} route={{ conversationId: 'c.one' }} />);
  expect(await screen.findByText('消息读取失败')).toBeInTheDocument();
  expect(screen.getByText('历史消息读取失败：temporary read failure')).toBeInTheDocument();
  expect(screen.queryByText('recovered')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  expect(await screen.findByText('recovered')).toBeInTheDocument();
  expect(attempts).toBe(2);
});

it('offers a first message when the agent has no conversation yet', async () => {
  const calls: string[] = [];
  const api: MessageReadApi = {
    query: async view => { calls.push(view); return []; },
    history: async (id) => { calls.push(`history:${id}`); return { entries: [], nextCursor: null }; },
    conversations: async () => { throw new Error('unexpected directory'); },
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  const caps: GuiCapabilities = {
    ...capabilities(api),
    chatSend: {
      storageName: 'test',
      pendingOperationKey: () => null,
      send: async () => { throw new Error('must not dispatch'); },
      recover: async () => ({ status: 'idle', notice: '没有可恢复的发送操作键。' }),
      sendWithKey: async () => { throw new Error('must not dispatch'); },
      recoverKey: async () => ({ status: 'idle', notice: '没有可恢复的发送操作键。' }),
      clear: () => undefined,
    },
  };
  render(<ChatHarness capabilities={caps} route={{ targetUri: TARGET }} />);
  expect(await screen.findByText('今天想和 one 做点什么？')).toBeInTheDocument();
  fireEvent.change(screen.getByRole('textbox', { name: '发消息' }), { target: { value: 'hello' } });
  expect(screen.getByRole('button', { name: '发送' })).toBeEnabled();
  await waitFor(() => expect(calls).toEqual(['inbox', 'outbox']));
});
