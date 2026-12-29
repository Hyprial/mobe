/**
 * #1487 (t1rd ruling, 2026-12-20): a conversation the user has is never hidden. With a target directory, a direct head
 * whose peer the connection cannot address (an agent no longer listed, a person the phone cannot message) stays in
 * recents and opens read-only: its history loads, there is no composer, and one line says why. A listed agent stays
 * sendable. jsdom evidence with hand-written ports only.
 */
import { useMemo, useState } from 'react';
import { vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { ChatView, ConnectedRecents, useChatController, type ConversationPorts } from '../../src/features/chat';
import { directNames, targetOf } from '../../src/features/chat-channels/impl/direct-targets';
import { ConnectedChatController, type ChatSendApi, type MessageReadApi } from '../../src/features/chat-channels';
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
