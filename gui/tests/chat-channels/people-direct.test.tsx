import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { TransportError } from '../../src/client';
import { ChatView, useChatController } from '../../src/features/chat';
import {
  ConnectedChatController, createChatSendApi, TabDrafts, useHistorySubscription,
  type ChatSendParams, type ConversationHead, type HistoryPage,
} from '../../src/features/chat-channels';

const LOCAL = 'user:u.00000000-0000-4000-8000-000000000001';
const PEER = 'user:u.ou_aaaaaaaaaaaaaaaa';
const OTHER = 'user:u.ou_bbbbbbbbbbbbbbbb';
const AGENT = 'agent:owner:node:worker';
const ORG = 'group-one';
const documentId = 'c.local';
const conversationId = 'default-local';

function person(targetUri: string, status = 'unknown', orgs = [ORG]) {
  return { targetKind: 'user', actor: targetUri, targetUri, displayName: 'Member', status, deliverable: true, orgs };
}

function message(messageId: string, from: string, to: string, createdAtMs: number) {
  return { kind: 'message' as const, messageId, conversationId, from, to, intent: 'request' as const,
    createdAtMs, message: messageId, origin: {} };
}

function directory(draftStore?: TabDrafts, isCurrentSession?: () => boolean) {
  const agents = [{ targetKind: 'agent', actor: AGENT, targetUri: AGENT, deliverable: true, status: 'online' }];
  const users = [person(LOCAL, 'local-inbox', []), person(PEER)];
  const heads: ConversationHead[] = [];
  const history = vi.fn(async (_id: string): Promise<HistoryPage> => ({ entries: [], nextCursor: null }));
  const targets = vi.fn(async (kind: string) => kind === 'agent' ? agents : users);
  const conversations = vi.fn(async () => ({ participant: 'user:owner', entries: heads, nextCursor: null }));
  const send = vi.fn(async (params: ChatSendParams) => ({
    ok: true, operationId: params.idempotencyKey, messageId: 'mine', conversationId,
    deliveries: [{ target: params.to[0], messageId: 'mine', conversationId }],
  }));
  const api = createChatSendApi({ send, keyLookup: async () => null }, { randomBytes: n => new Uint8Array(n) });
  const controller = new ConnectedChatController({ targets, identity: LOCAL.slice(5), conversations, history, send: api, draftStore, isCurrentSession });
  const caps: GuiCapabilities = {
    ...createWebGuiCapabilities(), chatTargets: targets, chatSession: { actor: LOCAL.slice(5), generation: 'one' },
    messageRead: { conversations, history, query: async () => [], lookup: async () => ({ status: 'unknown', reason: 'not-found' }) },
    chatSend: api,
  };
  return { controller, users, targets, heads, history, send, api, caps };
}

function Chat({ caps, targetUri, find }: {
  caps: GuiCapabilities; targetUri: string; find?: () => Promise<string | null>;
}) {
  const route = { targetUri, orgId: ORG };
  const chat = useChatController({ capabilities: caps, route, navigate: vi.fn(), findConversation: find });
  return <ChatView {...chat} />;
}

it('keeps only exact, remote, deliverable UID targets alongside agents', async () => {
  const { users, controller, targets } = directory();
  users.push(person('user:member'), person('user:u.member'), person(OTHER, 'online'),
    person('user:u.ou_cccccccccccccccc', 'unknown', []),
    { ...person('user:u.ou_dddddddddddddddd'), actor: PEER },
    { ...person('user:u.ou_eeeeeeeeeeeeeeee'), deliverable: false });
  await controller.start();
  expect(targets).toHaveBeenCalledWith('user');
  expect(controller.getSnapshot().targets).toEqual([
    expect.objectContaining({ id: AGENT, kind: 'agent' }),
    expect.objectContaining({ id: PEER, kind: 'human', displayName: 'Member' }),
  ]);
});

it('rejects conflicting local and remote identities and ambiguous directory rows', async () => {
  const { users, controller } = directory();
  users[0] = person(OTHER, 'local-inbox');
  await controller.start();
  expect(controller.getSnapshot().targets.map(row => row.id)).toEqual([AGENT]);
  users[0] = person(LOCAL, 'local-inbox');
  users.push(person(PEER, 'local-inbox'));
  await controller.refreshTargets();
  expect(controller.getSnapshot().targets.map(row => row.id)).toEqual([AGENT]);
});

it('uses the local inbox UID when the host and participant identify the reader by owner', async () => {
  const { caps, heads, history } = directory();
  heads.push({ peer: PEER, documentId, conversationId, lastMessageAtMs: 4 });
  history.mockResolvedValue({ entries: [
    message('sent', LOCAL, PEER, 1), message('third', OTHER, PEER, 2),
  ], nextCursor: null });
  render(<Chat caps={{ ...caps, chatSession: { actor: 'user:owner', generation: 'one' } }} targetUri={PEER} />);
  expect((await screen.findByText('sent')).closest('li')).toHaveAttribute('data-author', 'me');
  expect(screen.getByText('third').closest('li')).toHaveAttribute('data-author', 'other');
});

it('does not use cached permission when opening a member from a warm sidebar after a directory failure', async () => {
  const { caps, targets, history } = directory();
  const view = render(<Chat caps={caps} targetUri={AGENT} />);
  await screen.findByRole('textbox', { name: '发消息' });
  targets.mockRejectedValue(new Error('offline'));
  view.rerender(<Chat caps={caps} targetUri={PEER} />);
  await screen.findByText(/聊天对象读取失败/);
  expect(screen.queryByRole('textbox')).toBeNull();
  expect(history).not.toHaveBeenCalled();
});

it('sends once to the UID, adopts the default id, reads only the listed local document and deduplicates', async () => {
  const { controller, heads, history, send } = directory();
  await controller.start();
  controller.select(PEER);
  heads.push({ documentId, conversationId, peer: PEER, lastMessageAtMs: 5 });
  history.mockResolvedValue({ entries: [
    message('mine', LOCAL, PEER, 1), message('reply', PEER, LOCAL, 2),
  ], nextCursor: null });
  await controller.send(PEER, 'mine');
  expect(send).toHaveBeenCalledTimes(1);
  expect(send.mock.calls[0][0]).toMatchObject({ to: [PEER], message: 'mine' });
  expect(send.mock.calls[0][0]).not.toHaveProperty('conversationId');
  await waitFor(() => expect(controller.getSnapshot().entries[PEER]?.historyStatus).toBe('ready'));
  expect(history).toHaveBeenCalledWith(documentId, undefined, 'tail');
  expect(controller.getSnapshot().entries[PEER].messages.map(row => [row.id, row.author]))
    .toEqual([['mine', 'user'], ['reply', 'assistant']]);
  await controller.send(PEER, 'second');
  expect(send.mock.calls[1][0]).toMatchObject({ to: [PEER], conversationId });
});

it('discovers the first inbound message while an empty member chat is open and preserves the draft', async () => {
  const { controller, heads, history, send } = directory();
  await controller.start();
  controller.select(PEER);
  controller.setDraft(PEER, 'unfinished');
  heads.push({ peer: PEER, documentId, conversationId, lastMessageAtMs: 4 });
  history.mockResolvedValue({ entries: [message('first', PEER, LOCAL, 1)], nextCursor: null });
  await controller.refresh();
  expect(controller.getSnapshot().entries[PEER]).toMatchObject({
    documentId, conversationId, historyStatus: 'ready', messages: [{ text: 'first', author: 'assistant' }],
  });
  expect(controller.getSnapshot().drafts[PEER]).toBe('unfinished');
  expect(send).not.toHaveBeenCalled();
});

it('finds a first incoming member document without manual refresh and stops discovery after attachment', async () => {
  vi.useFakeTimers();
  const { controller, heads, history, send, caps } = directory();
  const list = caps.messageRead!.conversations;
  try {
    await controller.start();
    controller.select(PEER);
    controller.setDraft(PEER, 'unsent');
    await vi.advanceTimersByTimeAsync(2000);
    expect(history).not.toHaveBeenCalled();
    heads.push({ peer: PEER, documentId, conversationId, lastMessageAtMs: 4 });
    history.mockResolvedValue({ entries: [message('first', PEER, LOCAL, 4)], nextCursor: null });
    await vi.advanceTimersByTimeAsync(4000);
    expect(controller.getSnapshot().entries[PEER]).toMatchObject({ documentId, messages: [{ id: 'first' }] });
    expect(controller.getSnapshot().drafts[PEER]).toBe('unsent');
    vi.mocked(list).mockClear();
    await vi.advanceTimersByTimeAsync(120_000);
    expect(list).not.toHaveBeenCalled();
    expect(history).toHaveBeenCalledExactlyOnceWith(documentId, undefined, 'tail');
    expect(send).not.toHaveBeenCalled();
  } finally {
    controller.close();
    vi.useRealTimers();
  }
});

it('bounds empty member directory discovery and cancels it on deselection', async () => {
  vi.useFakeTimers();
  const { controller, history, caps } = directory();
  const list = vi.mocked(caps.messageRead!.conversations);
  try {
    await controller.start();
    list.mockClear();
    controller.select(PEER);
    await vi.advanceTimersByTimeAsync(240_000);
    expect(list).toHaveBeenCalledTimes(5);
    controller.select(PEER);
    controller.deselect();
    await vi.advanceTimersByTimeAsync(240_000);
    expect(list).toHaveBeenCalledTimes(5);
    expect(history).not.toHaveBeenCalled();
  } finally {
    controller.close();
    vi.useRealTimers();
  }
});

it('binds text and recap to the first incoming document when the tab actually persists drafts', async () => {
  const store = new TabDrafts(sessionStorage, 'first-member-chat', false);
  const { controller, heads, history, send } = directory(store);
  await controller.start();
  controller.select(PEER);
  const recap = { enabled: true, tags: 'notes' };
  controller.setDraft(PEER, 'unfinished');
  controller.setRecapDraft(PEER, recap);
  heads.push({ peer: PEER, documentId, conversationId, lastMessageAtMs: 3 });
  history.mockResolvedValue({ entries: [message('inbound', PEER, LOCAL, 1)], nextCursor: null });
  await controller.refresh();
  expect(controller.getSnapshot().drafts[PEER]).toBe('unfinished');
  expect(controller.getSnapshot().recapDrafts[PEER]).toEqual(recap);
  expect(store.read(['direct', PEER, conversationId])).toEqual({ text: 'unfinished', recap });
  expect(send).not.toHaveBeenCalled();
  store.retire(true);
});

it.each([false, true])('merges late device receipts across a paged direct conversation (new arrival %s)', async arrival => {
  const { controller, heads, history, send } = directory();
  const mine = message('mine', LOCAL, PEER, 30);
  const next = message('next', PEER, LOCAL, 35);
  heads.push({ peer: PEER, documentId, conversationId, lastMessageAtMs: 30 });
  history.mockResolvedValueOnce({ entries: [mine], nextCursor: null, headCursor: 'h30', nextOlderCursor: 'older' });
  await controller.start();
  controller.select(PEER);
  await waitFor(() => expect(controller.getSnapshot().entries[PEER]?.historyStatus).toBe('ready'));
  history.mockResolvedValueOnce({ entries: [message('old', PEER, LOCAL, 5)], nextCursor: null, nextOlderCursor: 'oldest' });
  await controller.loadMore(PEER);
  controller.setDraft(PEER, 'keep');
  const headCursor = arrival ? 'h35' : 'h30';
  const entries = arrival ? [next] : [];
  history.mockResolvedValueOnce({ entries, nextCursor: null, headCursor })
    .mockResolvedValueOnce({ entries: [{ ...mine, deliveryReceipt: 'delivered' }, ...entries],
      nextCursor: null, headCursor: 'tail', nextOlderCursor: 'displaced' });
  await controller.refresh();
  expect(history).toHaveBeenNthCalledWith(3, documentId, 'h30', 'after');
  expect(history).toHaveBeenNthCalledWith(4, documentId, undefined, 'tail');
  const snapshot = controller.getSnapshot();
  expect(snapshot.entries[PEER]).toMatchObject({
    messages: [{ text: 'old' }, { text: 'mine', deliveryReceipt: 'delivered' }, ...(arrival ? [{ text: 'next' }] : [])],
    headCursor, nextCursor: 'oldest',
  });
  expect(snapshot.drafts[PEER]).toBe('keep');
  expect(send).not.toHaveBeenCalled();
});

it.each([{ recordAvailable: false }, { pageCompleteness: 'syncing' as const }])(
  'keeps local edits and cursors when the supplemental tail is incomplete %j', async incomplete => {
    vi.useFakeTimers();
    const { controller, heads, history, send } = directory();
    const original = message('original', LOCAL, PEER, 30);
    const edited = { ...original, editedAtMs: 31, message: 'local change' };
    const next = message('incoming', PEER, LOCAL, 35);
    heads.push({ peer: PEER, documentId, conversationId, lastMessageAtMs: 30 });
    try {
      history.mockResolvedValueOnce({ entries: [edited], headCursor: 'h30', nextCursor: null, nextOlderCursor: 'older' });
      await controller.start();
      controller.select(PEER);
      await vi.advanceTimersByTimeAsync(1);
      controller.setDraft(PEER, 'keep');
      history.mockResolvedValueOnce({ entries: [next], nextCursor: null, headCursor: 'h35' })
        .mockResolvedValueOnce({ entries: [{ ...original, deliveryReceipt: 'delivered' }, next],
          headCursor: 'stale', nextCursor: null, ...incomplete })
        .mockResolvedValueOnce({ entries: [], nextCursor: null, headCursor: 'h35' })
        .mockResolvedValueOnce({ entries: [edited, next], nextCursor: null, headCursor: 'h35' });
      await controller.refresh();
      const current = () => controller.getSnapshot().entries[PEER];
      expect(current()).toMatchObject({
        messages: [{ text: 'local change', editedAtMs: 31 }, { text: 'incoming' }],
        headCursor: 'h35', nextCursor: 'older',
      });
      expect(current().messages[0].deliveryReceipt).toBeUndefined();
      await vi.advanceTimersByTimeAsync(30_000);
      expect(history).toHaveBeenCalledTimes(5);
      expect(history).toHaveBeenNthCalledWith(4, documentId, 'h35', 'after');
      expect(history).toHaveBeenLastCalledWith(documentId, undefined, 'tail');
      expect(current()).toMatchObject({ headCursor: 'h35', nextCursor: 'older', messages: [{ text: 'local change' }, { text: 'incoming' }] });
      expect(controller.getSnapshot().drafts[PEER]).toBe('keep');
      expect(send).not.toHaveBeenCalled();
    } finally {
      controller.close();
      vi.useRealTimers();
    }
  },
);

it('shows evidence only on my outgoing human rows, without asserting that the person read them', async () => {
  const { caps, heads, history, send } = directory();
  heads.push({ peer: PEER, documentId, conversationId, lastMessageAtMs: 5 });
  history.mockResolvedValue({ entries: [
    { ...message('delivered', LOCAL, PEER, 1), deliveryReceipt: 'delivered' },
    { ...message('expired', LOCAL, PEER, 2), deliveryReceipt: 'expired' },
    message('local', LOCAL, PEER, 3),
    { ...message('revised', LOCAL, PEER, 3), deliveryReceipt: 'delivered', editedAtMs: 10 },
    { ...message('theirs', PEER, LOCAL, 4), deliveryReceipt: 'delivered' },
    { ...message('different', OTHER, PEER, 5), deliveryReceipt: 'delivered' },
  ], nextCursor: null });
  render(<Chat caps={caps} targetUri={PEER} />);
  await screen.findByText('theirs');
  expect(screen.getByText('delivered').closest('li')).toHaveTextContent('已送达对方设备');
  expect(screen.getByText('expired').closest('li')).toHaveTextContent('已过期，送达未确认');
  expect(screen.getByText('local').closest('li')).toHaveTextContent('送达未确认');
  expect(screen.getByText('revised').closest('li')).toHaveTextContent('送达未确认');
  for (const id of ['theirs', 'different']) expect(screen.getByText(id).closest('li')).not.toHaveTextContent('送达');
  expect(screen.queryByText(/已读/)).toBeNull();
  expect(send).not.toHaveBeenCalled();
});

it('picks up a late, older inbound row without losing the forward cursor or duplicating entries', async () => {
  const { controller, heads, history, send } = directory();
  const recent = message('mine', LOCAL, PEER, 30);
  const late = message('late', PEER, LOCAL, 20);
  heads.push({ peer: PEER, documentId, conversationId, lastMessageAtMs: 30 });
  history.mockResolvedValueOnce({ entries: [recent], nextCursor: null, headCursor: 'h30', nextOlderCursor: 'older' });
  await controller.start();
  controller.select(PEER);
  await waitFor(() => expect(controller.getSnapshot().entries[PEER]?.historyStatus).toBe('ready'));
  controller.setDraft(PEER, 'keep');
  history.mockImplementation(async (_id, cursor?: string, mode?: string) => mode === 'tail'
    ? { entries: [late, recent], nextCursor: null, headCursor: 'h35', nextOlderCursor: 'displaced' }
    : { entries: [], nextCursor: null, headCursor: cursor });
  await controller.refresh();
  expect(history).toHaveBeenNthCalledWith(2, documentId, 'h30', 'after');
  expect(history).toHaveBeenNthCalledWith(3, documentId, undefined, 'tail');
  expect(controller.getSnapshot().entries[PEER]).toMatchObject({
    messages: [{ text: 'late' }, { text: 'mine' }], headCursor: 'h30', nextCursor: 'older',
  });
  history.mockResolvedValueOnce({ entries: [message('next', PEER, LOCAL, 35)], nextCursor: null, headCursor: 'h35' });
  await controller.refresh();
  expect(history).toHaveBeenNthCalledWith(4, documentId, 'h30', 'after');
  expect(history).toHaveBeenNthCalledWith(5, documentId, undefined, 'tail');
  expect(history).toHaveBeenCalledTimes(5);
  expect(controller.getSnapshot().entries[PEER]).toMatchObject({
    messages: [{ text: 'late' }, { text: 'mine' }, { text: 'next' }], headCursor: 'h35', nextCursor: 'older',
  });
  expect(controller.getSnapshot().drafts[PEER]).toBe('keep');
  expect(send).not.toHaveBeenCalled();
});

it('recovers a late inbound row together with a newer one when returning to a receive-only chat', async () => {
  const { controller, heads, history, send } = directory();
  const [one, two, three, four] = ['one', 'two', 'three', 'four'].map((id, index) =>
    message(id, PEER, LOCAL, (index + 1) * 10));
  heads.push({ peer: PEER, documentId, conversationId, lastMessageAtMs: 30 });
  history.mockResolvedValueOnce({ entries: [one, three], nextCursor: null, headCursor: 'h30', nextOlderCursor: 'older' });
  await controller.start();
  controller.select(PEER);
  await waitFor(() => expect(controller.getSnapshot().entries[PEER]?.historyStatus).toBe('ready'));
  controller.setDraft(PEER, 'keep');
  history.mockResolvedValueOnce({ entries: [four], nextCursor: null, headCursor: 'h40' })
    .mockResolvedValueOnce({ entries: [one, two, three, four], nextCursor: null, headCursor: 'other', nextOlderCursor: 'displaced' });
  await controller.refresh();
  expect(controller.getSnapshot().entries[PEER]).toMatchObject({
    messages: [{ text: 'one' }, { text: 'two' }, { text: 'three' }, { text: 'four' }],
    headCursor: 'h40', nextCursor: 'older',
  });
  expect(history).toHaveBeenNthCalledWith(2, documentId, 'h30', 'after');
  expect(history).toHaveBeenNthCalledWith(3, documentId, undefined, 'tail');
  expect(history).toHaveBeenCalledTimes(3);
  expect(controller.getSnapshot().drafts[PEER]).toBe('keep');
  expect(send).not.toHaveBeenCalled();
  controller.close();
});

it('recovers a transient network failure of the initial member read and stops when the login retires', async () => {
  let active = true;
  const { controller, heads, history, send } = directory(undefined, () => active);
  heads.push({ peer: PEER, documentId, conversationId, lastMessageAtMs: 3 });
  history.mockRejectedValueOnce(new TransportError('network', 'NETWORK_ERROR', 'offline', {
    method: 'conversations.history', requestId: null, status: null, dispatch: 'unknown',
    catalogDigest: null, attempts: 1, startedAt: 1, durationMs: 1,
  })).mockResolvedValue({ entries: [message('inbound', PEER, LOCAL, 3)], nextCursor: null });
  await controller.start();
  controller.select(PEER);
  await waitFor(() => expect(controller.getSnapshot().entries[PEER]?.historyStatus).toBe('error'));
  await controller.refresh();
  expect(controller.getSnapshot().entries[PEER]).toMatchObject({ historyStatus: 'ready', messages: [{ text: 'inbound' }] });
  active = false;
  await controller.refresh();
  expect(history).toHaveBeenCalledTimes(2);
  expect(send).not.toHaveBeenCalled();
});

it('limits recovery of a broken connection to two read-only attempts', async () => {
  const { controller, heads, history, send } = directory();
  heads.push({ peer: PEER, documentId, conversationId, lastMessageAtMs: 3 });
  history.mockRejectedValue(new TransportError('timeout', 'REQUEST_TIMEOUT', 'offline', {
    method: 'conversations.history', requestId: null, status: null, dispatch: 'unknown',
    catalogDigest: null, attempts: 1, startedAt: 1, durationMs: 1,
  }));
  await controller.start();
  controller.select(PEER);
  await waitFor(() => expect(controller.getSnapshot().entries[PEER]?.historyStatus).toBe('error'));
  for (let tick = 0; tick < 5; tick++) await controller.refresh();
  expect(history).toHaveBeenCalledTimes(3);
  expect(controller.getSnapshot().entries[PEER]?.historyStatus).toBe('error');
  expect(send).not.toHaveBeenCalled();
});

it('ignores the first history page when the login changes during the read', async () => {
  let active = true;
  const { controller, heads, history } = directory(undefined, () => active);
  heads.push({ peer: PEER, documentId, conversationId, lastMessageAtMs: 3 });
  history.mockImplementationOnce(async () => {
    active = false;
    return { entries: [message('inbound', PEER, LOCAL, 3)], nextCursor: null };
  });
  await controller.start();
  controller.select(PEER);
  await waitFor(() => expect(active).toBe(false));
  expect(controller.getSnapshot().entries[PEER]?.messages).toEqual([]);
});

it('refreshes once on foreground resume, stays idle and detaches the member subscription on unmount', () => {
  vi.useFakeTimers();
  const state = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
  const reader = { refresh: vi.fn(async () => {}), reconcile: vi.fn(async () => {}) };
  const stop = vi.fn();
  const watch = vi.fn(() => stop);
  const view = renderHook(() => useHistorySubscription(reader, documentId, watch));
  const visibility = (value: DocumentVisibilityState) => {
    state.mockReturnValue(value);
    document.dispatchEvent(new Event('visibilitychange'));
  };
  try {
    expect(watch).toHaveBeenCalledExactlyOnceWith(documentId, expect.any(Function));
    visibility('hidden');
    vi.advanceTimersByTime(9000);
    expect(reader.refresh).not.toHaveBeenCalled();
    visibility('visible');
    visibility('visible');
    expect(reader.refresh).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(60_000);
    expect(reader.refresh).toHaveBeenCalledTimes(1);
    view.unmount();
    expect(stop).toHaveBeenCalledTimes(1);
    visibility('hidden');
    visibility('visible');
    expect(reader.refresh).toHaveBeenCalledTimes(1);
  } finally {
    state.mockRestore();
    vi.useRealTimers();
  }
});

it('renders a sendable member chat and submits exactly one UID-only intent from the composer', async () => {
  const { caps, send } = directory();
  render(<Chat caps={caps} targetUri={PEER} />);
  const input = await screen.findByRole('textbox', { name: '发消息' });
  expect(screen.getByText('给 Member 发第一条消息。')).toBeInTheDocument();
  expect(screen.getByRole('tab', { name: 'Member · 私聊', selected: true })).toBeVisible();
  expect(screen.getAllByRole('tab')).toHaveLength(1);
  expect(screen.queryByRole('button', { name: /新建对话/ })).toBeNull();
  expect(screen.queryByText('帮我整理今天的待办')).toBeNull();
  fireEvent.change(input, { target: { value: 'hello' } });
  fireEvent.click(screen.getByRole('button', { name: '发送' }));
  await waitFor(() => expect(input).toHaveValue(''));
  expect(send).toHaveBeenCalledTimes(1);
  expect(send.mock.calls[0][0]).toEqual({
    to: [PEER], message: 'hello', summary: 'hello', idempotencyKey: expect.any(String),
  });
});

it.each([[LOCAL, PEER], [PEER, LOCAL]])('reopens %s’s own document and distinguishes participant, inbox and third-party authors', async (self, peer) => {
  const { users, caps, heads, history } = directory();
  users.splice(0, users.length, person(self, 'local-inbox', []), person(peer));
  const id = self === LOCAL ? 'c.first' : 'c.second';
  heads.push({ peer, documentId: id, conversationId, lastMessageAtMs: 3 });
  history.mockResolvedValue({ entries: [
    message('mine', self, peer, 1), message('alias', 'user:owner', peer, 2),
    message('theirs', peer, self, 3), message('third', OTHER, peer, 4),
  ], nextCursor: null });
  const find = vi.fn(async () => null);
  render(<Chat caps={{ ...caps, chatSession: { actor: self.slice(5), generation: 'one' } }} targetUri={peer} find={find} />);
  await screen.findByText('theirs');
  expect(find).not.toHaveBeenCalled();
  expect(history).toHaveBeenCalledWith(id, undefined, 'tail');
  for (const [text, author] of [['mine', 'me'], ['alias', 'me'], ['theirs', 'other'], ['third', 'other']]) {
    expect(screen.getByText(text).closest('li')).toHaveAttribute('data-author', author);
  }
});

it('rejects another organisation, then retries the directory and reopens existing history without sending', async () => {
  const { heads, caps, users, send, history } = directory();
  users[1] = person(PEER, 'unknown', ['group-other']);
  heads.push({ peer: PEER, documentId, conversationId, lastMessageAtMs: 4 });
  history.mockResolvedValue({ entries: [message('previous', PEER, LOCAL, 1)], nextCursor: null });
  render(<Chat caps={caps} targetUri={PEER} />);
  await screen.findByText('当前无法给这位成员发私信。');
  expect(screen.queryByRole('textbox')).toBeNull();
  expect(history).not.toHaveBeenCalled();
  users[1] = person(PEER);
  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  await screen.findByText('previous');
  expect(screen.getByRole('textbox')).toBeInTheDocument();
  expect(send).not.toHaveBeenCalled();
});

it('removes stale user access on a failed refresh but keeps the conversation listed (#1487)', async () => {
  const { controller, targets, heads, send } = directory();
  heads.push({ peer: PEER, documentId, conversationId, lastMessageAtMs: 4 });
  await controller.start();
  expect(controller.getSnapshot().sessions).toHaveLength(1);
  targets.mockImplementation(async kind => {
    if (kind === 'user') throw new Error('unreachable');
    return [{ targetKind: 'agent', actor: AGENT, targetUri: AGENT, deliverable: true, status: 'online' }];
  });
  await controller.refreshTargets();
  expect(controller.getSnapshot().targets.map(row => row.id)).toEqual([AGENT]);
  expect(controller.getSnapshot().sessions.map(head => head.peer)).toEqual([PEER]);
  await controller.send(PEER, 'must not send');
  expect(send).not.toHaveBeenCalled();
});

it('refuses owner names and malformed addresses before dispatch', async () => {
  const { api, send } = directory();
  for (const to of ['user:owner', 'user:u.owner', PEER + ':alias', ' ' + PEER, PEER + '\n']) {
    expect(await api.send({ to: [to], message: 'ignored' })).toMatchObject({ reason: 'target-not-canonical' });
  }
  expect(send).not.toHaveBeenCalled();
});

it('receives a first message after bounded discovery is idle and hands off to its document', async () => {
  const { caps, heads, history, send } = directory();
  const list = caps.messageRead!.conversations;
  const stop = vi.fn();
  const watch = vi.fn<NonNullable<GuiCapabilities['watchHistory']>>(() => stop);
  vi.useFakeTimers();
  const view = render(<Chat caps={{ ...caps, watchHistory: watch }} targetUri={PEER} />);
  try {
    await act(async () => vi.advanceTimersByTimeAsync(0));
    const input = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: 'my unfinished draft' } });
    await act(async () => vi.advanceTimersByTimeAsync(240_000));
    expect(watch).toHaveBeenCalledExactlyOnceWith(PEER, expect.any(Function));
    const before = vi.mocked(list).mock.calls.length;
    await act(async () => vi.advanceTimersByTimeAsync(240_000));
    expect(list).toHaveBeenCalledTimes(before);
    heads.push({ peer: PEER, documentId, conversationId, lastMessageAtMs: 1 });
    history.mockResolvedValue({ entries: [message('late first', PEER, LOCAL, 1)], nextCursor: null });
    const notice = watch.mock.calls[0][1];
    await act(async () => { notice('reset'); });
    expect(stop).toHaveBeenCalledTimes(1);
    expect(watch).toHaveBeenLastCalledWith(documentId, expect.any(Function));
    expect(screen.getByText('late first')).toBeVisible();
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('my unfinished draft');
    const reads = history.mock.calls.length;
    await act(async () => { notice('reset'); });
    expect(history).toHaveBeenCalledTimes(reads);
    expect(send).not.toHaveBeenCalled();
  } finally {
    view.unmount();
    vi.useRealTimers();
  }
});
