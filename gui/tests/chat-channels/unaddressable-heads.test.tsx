/**
 * #1487 (t1rd ruling, 2026-12-20): a conversation the user has is never hidden. With a target directory, a direct head
 * whose peer the connection cannot address (an agent no longer listed, a person the phone cannot message) stays in
 * recents and opens read-only: its history loads, there is no composer, and one line says why. A listed agent stays
 * sendable. jsdom evidence with hand-written ports only.
 */
import { useMemo, useState } from 'react';
import { vi } from 'vitest';
import { MethodRefusedError } from '../../src/client';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { ChatView, ConnectedRecents, useChatController, type ConversationPorts } from '../../src/features/chat';
import { directNames, targetOf } from '../../src/features/chat-channels/impl/direct-targets';
import { ConnectedChatController, createChatSendApi, type ChatSendApi, type ConnectedChatPort, type MessageReadApi } from '../../src/features/chat-channels';
import type { HostLinkPort } from '../../src/features/settings';
import type { GuiRoute } from '../../src/state/routes';

const WORKER = 'agent:owner:node:worker';
const GONE = 'agent:owner:node:gone';
const BOB = 'user:u.ou_' + 'b'.repeat(32);

const send: ChatSendApi = {
  storageName: 'test',
  pendingOperationKey: () => null,
  send: async () => ({ status: 'not-started', reason: 'capability-unavailable', notice: 'test' }),
  recover: async () => ({ status: 'idle', notice: '没有可恢复的发送操作键。' }),
  sendWithKey: async () => ({ status: 'not-started', reason: 'capability-unavailable', notice: 'test' }),
  recoverKey: async () => ({ status: 'idle', notice: '没有可恢复的发送操作键。' }),
  clear: () => undefined,
};

const read: MessageReadApi = {
  query: async () => [],
  history: async (documentId) => ({
    entries: [{ kind: 'message' as const, messageId: `m-${documentId}`, conversationId: documentId,
      from: documentId === 'c.bob' ? BOB : GONE, to: 'user:owner', intent: 'request' as const,
      createdAtMs: 1000, message: `history of ${documentId}`, origin: {} }],
    nextCursor: null, pageCompleteness: 'complete',
  }),
  lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  conversations: async () => ({
    entries: [
      { documentId: 'c.worker', conversationId: 'dc.worker', peer: WORKER, lastMessageAtMs: 3 },
      { documentId: 'c.gone', conversationId: 'dc.gone', peer: GONE, lastMessageAtMs: 2 },
      { documentId: 'c.bob', conversationId: 'dc.bob', peer: BOB, lastMessageAtMs: 1 },
    ],
    groups: [], nextCursor: null, recordAvailable: true,
  }),
};

const hostLink: HostLinkPort = {
  subscribe: () => () => {}, getSnapshot: () => null, switchTo: () => {}, addComputer: () => {}, disconnect: () => {},
};

type Directory = { readonly agents?: readonly unknown[]; readonly users?: readonly unknown[] | 'refused' };
const worker = { targetKind: 'agent', targetUri: WORKER, deliverable: true, actor: WORKER, displayName: 'worker-name' };
const listedBob = { targetKind: 'user', targetUri: BOB, deliverable: true, actor: BOB, status: 'unknown', orgs: ['org-1'] };

function directory({ agents = [worker], users = [] }: Directory = {}) {
  return async (kind: 'agent' | 'user') => {
    if (kind === 'agent') return agents as never;
    if (users === 'refused') throw new Error('INVALID_ARGUMENT');
    return users as never;
  };
}

function capabilities(phone: boolean, dir: Directory = phone ? { users: 'refused' } : {}): GuiCapabilities {
  return {
    ...createWebGuiCapabilities(),
    messageRead: read,
    chatSend: send,
    chatTargets: directory(dir),
    chatSession: { actor: 'user:owner', generation: phone ? 'phone' : 'desktop' },
    ...(phone ? { hostLink } : {}),
  };
}

function ChatShell({ caps, people }: { readonly caps: GuiCapabilities; readonly people?: ConversationPorts['people'] }) {
  const ports = useMemo(() => ({ avatar: {}, recap: {}, ...(people ? { people } : {}) }) as ConversationPorts, [people]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const navigate = (route: GuiRoute) => { if (route.page === 'chat') setConversationId(route.conversationId ?? null); };
  const chat = useChatController({ capabilities: caps, readPorts: ports, route: conversationId ? { conversationId } : {}, navigate });
  return <>
    <ConnectedRecents capabilities={caps} ports={ports} selectedId={conversationId} onOpen={setConversationId} />
    <ChatView {...chat} />
  </>;
}

async function open(name: RegExp) {
  const nav = await screen.findByRole('navigation', { name: '最近对话' });
  fireEvent.click(await within(nav).findByRole('button', { name }));
}

describe('direct heads the connection cannot address (#1487)', () => {
  it('rechecks a new member when opening their first DM from recents, without visiting notifications', async () => {
    const users: (typeof listedBob & { displayName: string })[] = [];
    const reply = vi.fn(send.send);
    const caps = { ...capabilities(false, { users }), chatSend: { ...send, send: reply } };
    render(<ChatShell caps={caps} />);
    const first = await screen.findByRole('button', { name: /^联系人/ });
    users.push({ ...listedBob, displayName: 'Bob' });
    fireEvent.click(first);
    expect(await screen.findByText('history of c.bob')).toBeVisible();
    expect(await screen.findByRole('heading', { name: 'Bob' })).toBeVisible();
    fireEvent.change(screen.getByRole('textbox', { name: '发消息' }), { target: { value: '收到' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(reply).toHaveBeenCalledExactlyOnceWith({
      to: [BOB], message: '收到', conversationId: 'dc.bob',
    }));
  });

  it('rechecks the next contact after the previous directory read failed', async () => {
    const other = 'user:u.ou_' + 'c'.repeat(32);
    const targets = vi.fn(directory());
    const messageRead = { ...read, conversations: async () => {
      const page = await read.conversations();
      return { ...page, entries: [...page.entries,
        { documentId: 'c.other', conversationId: 'dc.other', peer: other, lastMessageAtMs: 4 },
      ] };
    } };
    render(<ChatShell caps={{ ...capabilities(false), messageRead, chatTargets: targets }} />);
    await screen.findByRole('button', { name: /cccc/ });
    targets.mockRejectedValueOnce(new Error('directory unavailable'));
    await open(/cccc/);
    await screen.findByText('history of c.other');
    await waitFor(() => expect(targets.mock.calls.filter(([kind]) => kind === 'agent')).toHaveLength(2));
    targets.mockImplementation(directory({ users: [{ ...listedBob, displayName: 'Bob' }] }));
    await open(/bbbb/);
    expect(await screen.findByRole('heading', { name: 'Bob' })).toBeVisible();
    expect(screen.getByRole('textbox', { name: '发消息' })).toBeVisible();
    expect(targets.mock.calls.filter(([kind]) => kind === 'agent')).toHaveLength(3);
  });

  it.each(['accepted', 'unknown'] as const)('settles a delayed %s after a target refresh loses Bob', async status => {
    let finish!: (result: Awaited<ReturnType<ChatSendApi['send']>>) => void;
    const dispatch = vi.fn<ChatSendApi['send']>(() => new Promise(resolve => { finish = resolve; }));
    const targets = vi.fn(directory({ users: [listedBob] }));
    const recover = vi.fn(send.recover);
    const controller = new ConnectedChatController({
      targets, query: async () => [], conversations: read.conversations, history: read.history,
      send: { ...send, send: dispatch, recover }, identity: 'user:owner',
    });
    await controller.start();
    controller.select(BOB);
    await waitFor(() => expect(controller.getSnapshot().entries[BOB]?.historyStatus).toBe('ready'));
    controller.setDraft(BOB, 'reply');
    const sending = controller.send(BOB, 'reply');
    controller.select(GONE);
    targets.mockImplementation(directory({ users: 'refused' }));
    await controller.refreshTargets();
    expect(controller.getSnapshot().targets.some(row => row.id === BOB)).toBe(false);
    const operationKey = 'k'.repeat(43);
    finish(status === 'accepted'
      ? { status, operationKey, conversationId: 'dc.bob', messageId: 'sent', notice: 'ok' }
      : { status, operationKey, reason: 'dispatch-unknown', notice: 'check' });
    await sending;
    const snapshot = controller.getSnapshot();
    expect(snapshot.activeTargetId).toBe(GONE);
    expect(snapshot.entries[BOB].operation).toMatchObject({
      requestId: operationKey, status: status === 'accepted' ? 'success' : 'unknown',
    });
    expect(snapshot.recoveryPending).toBe(status === 'unknown');
    if (status === 'accepted') expect(snapshot.entries[BOB].messages.filter(m => m.id === 'sent')).toHaveLength(1);
    else expect(snapshot.entries[BOB].pendingMessage?.delivery).toBe('unknown');
    await controller.send(BOB, 'must not resend');
    expect(dispatch).toHaveBeenCalledTimes(1);
    targets.mockImplementation(directory({ users: [listedBob] }));
    await controller.refreshTargets();
    controller.select(BOB);
    expect(controller.getSnapshot().activeTargetId).toBe(BOB);
    if (status === 'unknown') {
      recover.mockResolvedValueOnce({
        status: 'accepted', operationKey, conversationId: 'dc.bob', messageId: 'sent', notice: 'ok',
      });
      await controller.recover();
      expect(controller.getSnapshot().entries[BOB].operation?.status).toBe('success');
      expect(controller.getSnapshot().recoveryPending).toBe(false);
      expect(dispatch).toHaveBeenCalledTimes(1);
    }
    controller.close();
  });

  it('coalesces a stored key and separates an abandoned lookup from its successor', async () => {
    let key: string | null = null;
    let seed = 0;
    const callbacks: Array<() => void> = [];
    const keyLookup = vi.fn(({ operationKey }: { operationKey: string }) => new Promise(resolve => {
      const messageId = callbacks.length === 0 ? 'abandoned' : 'settled';
      callbacks.push(() => resolve({ status: 'accepted', commandId: operationKey, conversationId: 'dc.bob', messageId }));
    }));
    const dispatch = vi.fn(async () => { throw new Error('lost response'); });
    const api = createChatSendApi({ send: dispatch, keyLookup }, {
      storage: { getItem: () => key, setItem: (_, value) => { key = value; }, removeItem: () => { key = null; } },
      randomBytes: size => new Uint8Array(size).fill(++seed),
    });
    const controller = new ConnectedChatController({
      targets: directory({ users: [listedBob] }), query: async () => [], conversations: read.conversations,
      history: read.history, send: api, identity: 'user:owner',
    });
    await controller.start();
    controller.select(BOB);
    await waitFor(() => expect(controller.getSnapshot().entries[BOB]?.historyStatus).toBe('ready'));
    await controller.send(BOB, 'old reply');
    const oldKey = api.pendingOperationKey();
    expect(oldKey).toBeTruthy();
    const old = controller.recover();
    expect(controller.recover()).toBe(old);
    controller.abandon();
    expect(api.pendingOperationKey()).toBeNull();
    await controller.send(BOB, 'new reply');
    const newKey = api.pendingOperationKey();
    expect(newKey).toBeTruthy();
    expect(newKey).not.toBe(oldKey);
    const next = controller.recover();
    expect(controller.recover()).toBe(next);
    expect(keyLookup.mock.calls).toEqual([[{ operationKey: oldKey }], [{ operationKey: newKey }]]);
    callbacks[0]();
    await old;
    expect(api.pendingOperationKey()).toBe(newKey);
    expect(controller.getSnapshot().entries[BOB].operation).toMatchObject({ requestId: newKey, status: 'unknown' });
    callbacks[1]();
    await next;
    expect(api.pendingOperationKey()).toBeNull();
    const entry = controller.getSnapshot().entries[BOB];
    expect(entry.operation).toMatchObject({ requestId: newKey, status: 'success' });
    expect(entry.messages.filter(row => row.id === 'settled' || row.id === 'abandoned').map(row => row.id)).toEqual(['settled']);
    expect(dispatch).toHaveBeenCalledTimes(2);
    controller.close();
  });

  it.each(['overlap', 'late refusal'] as const)('keeps a settled receipt through %s', async scenario => {
    const operationKey = 'k'.repeat(43);
    const dispatch = vi.fn<ChatSendApi['send']>().mockResolvedValue({
      status: 'unknown', operationKey, reason: 'dispatch-unknown', notice: 'check',
    });
    const recover = vi.fn(send.recover);
    const history = vi.fn(read.history!);
    const targets = vi.fn(directory({ users: [listedBob] }));
    const reportUnavailable = vi.fn();
    const controller = new ConnectedChatController({
      targets, query: async () => [], conversations: read.conversations, history, reportUnavailable,
      send: { ...send, send: dispatch, recover }, identity: 'user:owner',
    });
    await controller.start();
    controller.select(BOB);
    await waitFor(() => expect(controller.getSnapshot().entries[BOB]?.historyStatus).toBe('ready'));
    await controller.send(BOB, 'one reply');
    targets.mockImplementation(directory({ users: 'refused' }));
    await controller.refreshTargets();
    recover.mockClear();
    const accepted = {
      status: 'accepted' as const, operationKey, conversationId: 'dc.bob', messageId: 'sent', notice: 'ok',
    };
    if (scenario === 'overlap') {
      let accept!: () => void;
      recover.mockImplementationOnce(() => new Promise(resolve => { accept = () => resolve(accepted); }));
      const first = controller.recover();
      const second = controller.recover();
      accept();
      await Promise.all([first, second]);
      expect(recover).toHaveBeenCalledTimes(1);
    } else {
      let refuse!: () => void;
      history.mockImplementationOnce(() => new Promise((_, reject) => {
        refuse = () => reject(new MethodRefusedError('conversations.history', 'METHOD_NOT_FOUND'));
      }));
      controller.select(BOB);
      await waitFor(() => expect(refuse).toBeDefined());
      recover.mockResolvedValueOnce(accepted);
      await controller.recover();
      refuse();
      await waitFor(() => expect(controller.getSnapshot().entries[BOB]?.historyStatus).toBe('ready'));
      expect(reportUnavailable).toHaveBeenCalled();
    }
    const after = controller.getSnapshot();
    expect(after.recoveryPending).toBe(false);
    expect(after.entries[BOB].operation).toMatchObject({ requestId: operationKey, status: 'success' });
    expect(after.entries[BOB].pendingMessage).toBeUndefined();
    expect(after.entries[BOB].messages.filter(row => row.id === 'sent')).toHaveLength(1);
    expect(dispatch).toHaveBeenCalledTimes(1);
    controller.close();
  });

  it('settles the original lookup before its directory row returns without disturbing the open chat', async () => {
    const operationKey = 'k'.repeat(43);
    const dispatch = vi.fn<ChatSendApi['send']>().mockResolvedValue({
      status: 'unknown', operationKey, reason: 'dispatch-unknown', notice: 'check',
    });
    const recover = vi.fn(send.recover);
    const targets = vi.fn(directory({ users: [listedBob] }));
    const controller = new ConnectedChatController({
      targets, query: async () => [], conversations: read.conversations, history: read.history,
      send: { ...send, send: dispatch, recover }, identity: 'user:owner',
    });
    await controller.start();
    controller.select(BOB);
    await waitFor(() => expect(controller.getSnapshot().entries[BOB]?.historyStatus).toBe('ready'));
    await controller.send(BOB, 'one reply');
    controller.select(WORKER);
    await waitFor(() => expect(controller.getSnapshot().entries[WORKER]?.historyStatus).toBe('ready'));
    controller.setDraft(WORKER, 'keep this draft');
    const before = controller.getSnapshot().entries[WORKER].messages;
    targets.mockImplementation(directory({ users: 'refused' }));
    await controller.refreshTargets();
    expect(controller.getSnapshot().targets.some(row => row.id === BOB)).toBe(false);
    recover.mockResolvedValueOnce({
      status: 'accepted', operationKey, conversationId: 'dc.bob', messageId: 'sent', notice: 'ok',
    });
    await controller.recover();
    const after = controller.getSnapshot();
    expect(after.activeTargetId).toBe(WORKER);
    expect(after.entries[WORKER].messages).toEqual(before);
    expect(after.drafts[WORKER]).toBe('keep this draft');
    expect(after.recoveryPending).toBe(false);
    expect(after.entries[BOB].operation).toMatchObject({ requestId: operationKey, status: 'success' });
    expect(after.entries[BOB].pendingMessage).toBeUndefined();
    await controller.send(BOB, 'blocked');
    targets.mockImplementation(directory({ users: [listedBob] }));
    await controller.refreshTargets();
    controller.select(BOB);
    await waitFor(() => expect(controller.getSnapshot().entries[BOB]?.historyStatus).toBe('ready'));
    expect(controller.getSnapshot().entries[BOB].messages.filter(m => m.id === 'sent')).toHaveLength(1);
    expect(dispatch).toHaveBeenCalledTimes(1);
    controller.close();
  });

  it('keeps an unverified peer read-only after a single directory recheck', async () => {
    const targets = vi.fn(directory({ users: [{ ...listedBob, deliverable: false }] }));
    render(<ChatShell caps={{ ...capabilities(false), chatTargets: targets }} />);
    await open(/^联系人/);
    expect(await screen.findByText('history of c.bob')).toBeVisible();
    expect(screen.getByText('这位联系人现在不能接收消息，只能查看。')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(targets.mock.calls.filter(([kind]) => kind === 'user')).toHaveLength(2);
  });

  it('keeps a removed agent listed and read-only on the desktop', async () => {
    render(<ChatShell caps={capabilities(false)} />);
    await open(/^未知 Agent/);
    expect(await screen.findByText('history of c.gone')).toBeVisible();
    expect(screen.getByText('这个 Agent 已不在目录中，只能查看。')).toBeVisible();
    expect(screen.getByText('账号服务不可用，请检查本机服务后刷新状态。')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
  });

  it('rechecks the original agent when the same conversation reconnects', async () => {
    let agents: Awaited<ReturnType<NonNullable<ConnectedChatPort['targets']>>> = [worker];
    const targets: NonNullable<ConnectedChatPort['targets']> = vi.fn(async (kind) => kind === 'agent' ? agents : []);
    render(<ChatShell caps={{ ...capabilities(false), chatTargets: targets }} />);
    await open(/worker-name/);
    expect(await screen.findByText('history of c.worker')).toBeVisible();
    agents = [];
    fireEvent(window, new Event('online'));
    await waitFor(() => expect(screen.getByText('账号服务不可用，请检查本机服务后刷新状态。')).toBeVisible());
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
  });

  it('keeps a person DM listed and read-only on the phone', async () => {
    render(<ChatShell caps={capabilities(true)} />);
    await open(/^联系人/);
    expect(await screen.findByText('history of c.bob')).toBeVisible();
    expect(screen.getByText('不能从手机给联系人发消息，只能查看。')).toBeVisible();
    expect(screen.getByRole('heading', { name: '联系人' })).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
  });

  it('keeps a listed agent sendable under its display name', async () => {
    render(<ChatShell caps={capabilities(true)} />);
    await open(/worker-name/);
    const box = await screen.findByRole('textbox', { name: '发消息' });
    expect(box).toHaveAttribute('placeholder', '给 worker-name 发消息');
    await waitFor(() => expect(screen.queryByText(/只能查看/)).toBeNull());
  });

  it('keeps a listed person sendable on the desktop', async () => {
    render(<ChatShell caps={capabilities(false, { users: [listedBob] })} />);
    await open(/^联系人/);
    expect(await screen.findByRole('textbox', { name: '发消息' })).toBeVisible();
    expect(screen.queryByText(/只能查看/)).toBeNull();
  });

  it('says a person cannot be read when the desktop cannot read people', async () => {
    render(<ChatShell caps={capabilities(false, { users: 'refused' })} />);
    await open(/^联系人/);
    expect(await screen.findByText('当前连接读不到联系人目录，只能查看。')).toBeVisible();
  });

  it('says a listed agent cannot receive rather than calling it removed', async () => {
    const parked = { targetKind: 'agent', targetUri: GONE, deliverable: false, actor: GONE };
    render(<ChatShell caps={capabilities(false, { agents: [worker, parked] })} />);
    await open(/^未知 Agent/);
    expect(await screen.findByText('这个 Agent 现在不能接收消息，只能查看。')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
  });
});

describe('names of direct conversations (#1487, t1rd ruling 2026-12-24)', () => {
  const parked = { targetKind: 'agent', targetUri: GONE, deliverable: false, actor: GONE, displayName: 'parked-name' };

  it.each([['phone', true], ['desktop', false]] as const)('names a listed agent that cannot receive now on the %s', async (_name, phone) => {
    const { container } = render(<ChatShell caps={capabilities(phone, { agents: [worker, parked], ...(phone ? { users: 'refused' as const } : {}) })} />);
    await open(/^parked-name/);
    expect(await screen.findByRole('heading', { name: 'parked-name' })).toBeInTheDocument();
    expect(await screen.findByText('这个 Agent 现在不能接收消息，只能查看。')).toBeVisible();
    expect(container.textContent).not.toContain(GONE);
    expect(screen.queryByText('高级')).toBeNull();
  });

  it('never shows an address on the phone outside 高级, where it can be copied', async () => {
    const writeText = vi.fn(async () => undefined);
    vi.stubGlobal('navigator', Object.assign(Object.create(navigator), { clipboard: { writeText } }));
    try {
      const { container } = render(<ChatShell caps={capabilities(true)} />);
      const nav = await screen.findByRole('navigation', { name: '最近对话' });
      await within(nav).findByRole('button', { name: /^联系人/ });
      expect(container.textContent).not.toMatch(/agent:|user:/);
      await open(/^未知 Agent/);
      const advanced = (await screen.findByText('高级')).closest('details')!;
      expect(advanced).not.toHaveAttribute('open');
      expect(within(advanced).getByText(GONE)).toBeInTheDocument();
      fireEvent.click(within(advanced).getByText('复制地址'));
      await waitFor(() => expect(writeText).toHaveBeenCalledWith(GONE));
      expect(await within(advanced).findByText('已复制')).toBeInTheDocument();
      expect(screen.queryByText(/已移除/)).toBeNull();
    } finally { vi.unstubAllGlobals(); }
  });

  it('reads a person name from the member list the desktop can read', async () => {
    const people = async () => [{ owner: BOB.slice('user:'.length), displayName: 'Bob Li' }] as never;
    render(<ChatShell caps={capabilities(false)} people={people} />);
    await open(/^Bob Li/);
    expect(await screen.findByRole('heading', { name: 'Bob Li' })).toBeInTheDocument();
  });

  it('tells unnamed conversations of one kind apart by the end of the address', () => {
    const names = directNames([GONE, 'agent:owner:node:lost', BOB, WORKER, WORKER], [targetOf(worker as never)], undefined);
    expect([...names.values()].map(row => row.title)).toEqual(['未知 Agent · gone', '未知 Agent · lost', '联系人', 'worker-name']);
  });
});

describe('the controller with heads it cannot address (#1487)', () => {
  async function started() {
    const sent: unknown[] = [];
    const controller = new ConnectedChatController({
      targets: directory({ users: 'refused' }), query: async () => [],
      conversations: read.conversations, history: read.history,
      send: { ...send, send: async intent => { sent.push(intent); return send.send(intent); } },
      identity: 'user:owner',
    });
    await controller.start();
    return { controller, sent };
  }

  it('never sends to a person or a removed agent it lists read-only', async () => {
    const { controller, sent } = await started();
    for (const peer of [BOB, GONE]) {
      controller.select(peer);
      expect(controller.getSnapshot().activeTargetId).toBe(peer);
      await controller.send(peer, 'hello');
      controller.select(peer, 'new');
      await controller.send(peer, 'hello');
    }
    expect(sent).toEqual([]);
  });

  it('keeps the person head through a target refresh', async () => {
    const { controller } = await started();
    await controller.refreshTargets();
    expect(controller.getSnapshot().sessions.map(head => head.peer)).toEqual([WORKER, GONE, BOB]);
  });
});
