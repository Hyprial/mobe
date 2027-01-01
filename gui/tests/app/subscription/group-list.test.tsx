// @vitest-environment jsdom
// The recent list and an open group's members follow the groups frame (#1892, design group-list-notice §5 and §7).
// Real connection, capabilities, controllers and hooks over a fake transport: counts are requests that reached
// the transport. The session check always answers current, as the session watcher does. Fake timers, no daemon.
import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { askForChangeFrames, createBackendConnection, superviseStream } from '../../../src/app/backend/connection';
import { createConnectedGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import { useChatController } from '../../../src/features/chat';
import { ConnectedChatController } from '../../../src/features/chat-channels';
import { useConversationDirectory } from '../../../src/features/chat/impl/recents/use-conversation-directory';
import type { GuiRoute } from '../../../src/state/routes';

type Row = Record<string, unknown>;
type End = 'disconnected' | 'refused' | 'invalid';
const ALICE = 'user:alice';
const WORKER = `agent:alice:node:a.${'w'.repeat(26)}`;
const DIRECT = `c.${'d'.repeat(26)}`;
const GROUP = `g.${'a'.repeat(26)}`;
const OTHER = `g.${'b'.repeat(26)}`;
const METHODS = ['conversations.list', 'conversations.get', 'conversations.history', 'agent.list'];
const WRITES = ['conversations.create', 'message.send', 'message.send.key_lookup', 'conversations.post'];

const group = (conversationId: string, title: string): Row => ({
  kind: 'group', groupId: conversationId, conversationId, legacyConversationId: conversationId, title,
  memberCount: 2, lastMessageAtMs: 2_000, lastMessageId: null, messages: 0, messageClass: 'interaction',
});
const direct: Row = {
  conversationId: DIRECT, legacyConversationId: 'direct-1', peer: WORKER, lastMessageAtMs: 3_000, lastMessageId: 'm', messages: 1,
};

function daemon(input: { readonly refuse?: (params: Row, count: number) => boolean; readonly refusal?: End; readonly methods?: readonly string[]; readonly supervised?: boolean } = {}) {
  const world = { rows: [direct] as Row[], denied: '', fail: false, available: true,
    delayedDenial: undefined as Promise<void> | undefined, hold: undefined as Promise<void> | undefined };
  const calls: string[] = [];
  const streams: { params: Row; signal: AbortSignal; emit(type: string, extra?: Row): void; end(reason?: End): void }[] = [];
  const connection = createBackendConnection({
    async invoke<T>(method: string, params: object = {}): Promise<T> {
      calls.push(method);
      const { conversationId } = params as Row;
      if (method === 'conversations.list') {
        const rows = world.rows;
        if (world.hold) await world.hold;
        if (world.fail) throw new Error('daemon unavailable');
        return { ok: true, participant: ALICE, conversations: rows, nextCursor: null, recordAvailable: world.available } as T;
      }
      if (method === 'conversations.history') {
        if (conversationId === world.denied) {
          if (world.delayedDenial) await world.delayedDenial;
          throw Object.assign(new Error('refused'), { code: 'CONVERSATION_NOT_MEMBER' });
        }
        const entries = conversationId === DIRECT ? [{ kind: 'message', messageId: 'm', conversationId, from: WORKER, to: ALICE,
          intent: 'reply', createdAtMs: 3_000, message: 'open message', origin: {}, messageClass: 'interaction' }] : [];
        return { ok: true, conversationId, entries, nextCursor: null, recordAvailable: true, pageCompleteness: 'complete' } as T;
      }
      if (method === 'conversations.get') {
        return { ok: true, conversationId, groupId: conversationId, kind: 'group', title: 'g', createdBy: ALICE, createdAtMs: 1,
          self: ALICE, canManageMembers: true, members: [
            { memberId: ALICE, kind: 'user', displayName: 'alice', manager: true, joinedAtMs: 1, addedBy: ALICE, canPublish: true },
          ] } as T;
      }
      if (method === 'agent.list') return { ok: true, agents: [], agentsWithoutRoutine: [] } as T;
      throw new Error(`unexpected ${method}`);
    },
    stream(_method, params, signal, receive) {
      const refused = input.refuse?.(params as Row, streams.length) ?? false;
      return new Promise<End>(resolve => {
        let seq = 0;
        const handle = {
          params: params as Row, signal,
          emit(type: string, extra: Row = {}) {
            seq += 1;
            receive(new TextEncoder().encode(`event: ${type}\ndata: ${JSON.stringify({ type, seq, epoch: 'e1', phase: 'serving', ...extra })}\n\n`));
          },
          end: (reason: End = 'disconnected') => resolve(reason),
        };
        streams.push(handle);
        const beat = setInterval(() => { if (seq) receive(new TextEncoder().encode(': ping\n\n')); }, 15_000);
        signal.addEventListener('abort', () => { clearInterval(beat); resolve('disconnected'); }, { once: true });
        if (refused) resolve(input.refusal ?? 'invalid');
        else queueMicrotask(() => handle.emit('reset', { reason: 'open' }));
      });
    },
  }, {
    interfaceVersion: 1, driver: 'daemon', phase: 'ready', generation: 'one', catalogDigest: 'pin', principalActor: ALICE,
    methods: [
      ...(input.methods ?? METHODS).map(name => ({ name, callable: true, state: 'available', mutates: false })),
      ...(input.methods ? [] : WRITES).map(name => ({ name, callable: true, state: 'available', mutates: name !== 'message.send.key_lookup' })),
      { name: 'daemon.subscribe', callable: true, state: 'available', mutates: false, mode: 'server-stream' as const },
    ],
  });
  connections.push(connection);
  if (input.supervised !== false) superviseStream(connection, async () => true);
  return {
    world, calls, streams, connection, last: () => streams.at(-1)!,
    count: (method = 'conversations.list') => calls.filter(name => name === method).length,
  };
}

const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
function page(capabilities: GuiCapabilities, initial: Extract<GuiRoute, { page: 'chat' }>) {
  const navigate = vi.fn();
  const view = renderHook(({ route }) => ({
    chat: useChatController({ capabilities, route, navigate }),
    recent: useConversationDirectory({ capabilities }),
  }), { initialProps: { route: initial } });
  return { ...view, navigate };
}
function show(state: 'visible' | 'hidden') {
  visibility = state;
  document.dispatchEvent(new Event('visibilitychange'));
}

let connections: { retire(): void }[] = [];
let visibility: 'visible' | 'hidden' = 'visible';
beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(Math, 'random').mockReturnValue(0.5);
  visibility = 'visible';
  vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visibility);
});
afterEach(() => {
  for (const connection of connections) connection.retire();
  connections = [];
  vi.restoreAllMocks();
  vi.useRealTimers();
});

async function open(input: Parameters<typeof daemon>[0] = {}, conversationId = DIRECT, rows: Row[] = [direct]) {
  const d = daemon(input);
  d.world.rows = rows;
  askForChangeFrames(d.connection);
  const capabilities = createConnectedGuiCapabilities(d.connection);
  const view = page(capabilities, { page: 'chat', conversationId });
  await pass(3000);
  return { d, view };
}
it.each([DIRECT, GROUP])('message recheck disables access on denial before any directory notice for %s', async id => {
  const { d, view } = await open({}, id, [direct, group(GROUP, 'Open')]);
  const actions = () => view.result.current.chat.actions;
  d.calls.length = 0;
  d.world.denied = id;
  await act(async () => { await actions().onRecheck!('m', 'open message').catch(() => null); });
  expect(actions().onRecheck).toBeUndefined();
  expect(actions().onSend).toBeUndefined();
  expect(d.count('conversations.history')).toBe(2);
  d.world.denied = '';
  await act(async () => { actions().onRetryRead?.(); });
  await pass(1000);
  expect(actions().onRecheck).toBeDefined();
});

it.each([DIRECT, GROUP])('message recheck handles denial after closing details while still in %s', async id => {
  const { d, view } = await open({}, id, [direct, group(GROUP, 'Open')]);
  let release!: () => void;
  const dialog = new AbortController();
  d.calls.length = 0;
  d.world.denied = id;
  d.world.delayedDenial = new Promise<void>(resolve => { release = resolve; });
  const pending = view.result.current.chat.actions.onRecheck!('m', 'open message', false, dialog.signal);
  expect(d.count('conversations.history')).toBe(1);
  dialog.abort();
  await act(async () => { release(); await pending; });
  expect(view.result.current.chat.actions.onRecheck).toBeUndefined();
  expect(view.result.current.chat.actions.onSend).toBeUndefined();
  expect(d.count('conversations.history')).toBe(2);
});

it('keeps direct history when both details close before the newer read succeeds', async () => {
  const { d, view } = await open();
  const actions = () => view.result.current.chat.actions;
  const check = actions().onRecheck!;
  const first = new AbortController();
  const second = new AbortController();
  let release!: () => void;
  d.world.denied = DIRECT;
  d.world.delayedDenial = new Promise<void>(resolve => { release = resolve; });
  const old = check('m', 'open message', false, first.signal);
  first.abort();
  d.world.denied = '';
  const latest = check('m', 'open message', false, second.signal);
  second.abort();
  expect(await latest).toBeNull();
  const before = view.result.current.chat.model.items;
  const count = d.count('conversations.history');
  await act(async () => { release(); await old; });
  expect(d.count('conversations.history')).toBe(count);
  expect(view.result.current.chat.model.items).toEqual(before);
  expect(actions().onRecheck).toBeDefined();
  expect(actions().onSend).toBeDefined();
});

it.each(['reopen', 'refresh', 'older refresh'])('preserves the current direct conversation after successful %s', async order => {
  const { d, view } = await open();
  const actions = () => view.result.current.chat.actions;
  const dialog = new AbortController();
  let release!: () => void;
  d.world.denied = DIRECT;
  d.world.delayedDenial = new Promise<void>(resolve => { release = resolve; });
  const check = actions().onRecheck!;
  const pending = order === 'older refresh' ? actions().onRefreshHistory!() : check('m', 'open message', false, dialog.signal);
  dialog.abort();
  d.world.denied = '';
  if (order === 'refresh') {
    await act(async () => { actions().onRefreshHistory!(); });
  } else {
    expect(await check('m', 'open message')).toBe('已写入原对话');
  }
  await act(async () => { actions().onDraftChange!('new draft'); });
  const items = view.result.current.chat.model.items;
  expect(items.length).toBeGreaterThan(0);
  const count = d.count('conversations.history');
  await act(async () => { release(); await pending; });
  expect(d.count('conversations.history')).toBe(count);
  expect(view.result.current.chat.model.items).toEqual(items);
  expect(view.result.current.chat.model.composer.draft).toBe('new draft');
  expect(actions().onRecheck).toBeDefined();
  expect(actions().onSend).toBeDefined();
});

it.each([DIRECT, GROUP])('ignores an old denial after restoring history in the same conversation %s', async id => {
  const { d, view } = await open({}, id, [direct, group(GROUP, 'Open')]);
  const actions = () => view.result.current.chat.actions;
  let release!: () => void;
  d.world.denied = id;
  d.world.delayedDenial = new Promise<void>(resolve => { release = resolve; });
  const pending = actions().onRecheck!('m', 'open message');
  d.world.delayedDenial = undefined;
  await act(async () => { actions().onRefreshHistory!(); });
  await pass(1000);
  expect(actions().onRecheck).toBeUndefined();
  d.world.denied = '';
  await act(async () => { actions().onRetryRead!(); });
  await pass(1000);
  expect(actions().onRecheck).toBeDefined();
  await act(async () => { actions().onDraftChange!('after rejoin'); });
  const before = view.result.current.chat.model.items;
  const count = d.count('conversations.history');
  await act(async () => { release(); await pending; });
  expect(d.count('conversations.history')).toBe(count);
  expect(view.result.current.chat.model.items).toEqual(before);
  expect(view.result.current.chat.model.composer.draft).toBe('after rejoin');
  expect(actions().onRecheck).toBeDefined();
  expect(actions().onSend).toBeDefined();
});

it.each([DIRECT, GROUP])('message recheck ignores a late denial after leaving %s', async id => {
  const { d, view } = await open({}, id, [direct, group(GROUP, 'Open')]);
  let release!: () => void;
  d.world.denied = id;
  d.world.delayedDenial = new Promise<void>(resolve => { release = resolve; });
  const dialog = new AbortController();
  const pending = view.result.current.chat.actions.onRecheck!('m', 'open message', false, dialog.signal);
  dialog.abort();
  view.rerender({ route: { page: 'chat', conversationId: id === DIRECT ? GROUP : DIRECT } });
  await pass(1000);
  const count = d.count('conversations.history');
  expect(view.result.current.chat.actions.onRecheck).toBeDefined();
  await act(async () => { release(); await pending; });
  expect(d.count('conversations.history')).toBe(count);
  expect(view.result.current.chat.actions.onRecheck).toBeDefined();
});

const listed = (view: ReturnType<typeof page>) => view.result.current.recent.rows.map(row => row.title);

it('shows a new group while a private chat stays open, with one read and nothing else changed', async () => {
  const { d, view } = await open();
  expect(d.last().params).toEqual({ conversationId: DIRECT, agents: true, groups: true });
  const before = view.result.current.chat.model;
  const draft = 'half a sentence';
  await act(async () => { view.result.current.chat.actions.onDraftChange?.(draft); });
  d.calls.length = 0;
  d.world.rows = [direct, group(GROUP, 'New group')];
  d.last().emit('groups');
  await pass(500);
  expect(listed(view)).toContain('New group');
  expect(d.calls).toEqual(['conversations.list']);
  const after = view.result.current.chat.model;
  expect(after.composer.draft).toBe(draft);
  expect(before.items.length).toBeGreaterThan(0);
  expect(after.items).toEqual(before.items);
  expect(after.subject).toEqual(before.subject);
  expect(view.navigate).not.toHaveBeenCalled();
  d.world.rows = [direct];
  d.last().emit('groups');
  await pass(500);
  expect(listed(view)).not.toContain('New group');
});

it('adds the first human DM to recents without leaving the group or replacing its draft', async () => {
  const current = group(GROUP, 'Open');
  const { d, view } = await open({}, GROUP, [current]);
  const peer = 'user:u.ou_' + 'b'.repeat(32);
  const incoming = () => view.result.current.recent.rows.filter(row => row.objectId === peer);
  expect(incoming()).toHaveLength(0);
  const draft = '待办草稿';
  await act(async () => { view.result.current.chat.actions.onDraftChange?.(draft); });
  const before = view.result.current.chat.model;
  expect(before.composer.draft).toBe(draft);
  d.calls.length = 0;
  d.world.rows = [current, { ...direct, peer }];
  d.last().emit('groups');
  d.last().emit('groups');
  await pass(500);
  expect(incoming()).toMatchObject([{ kind: 'direct', conversationId: DIRECT }]);
  expect(d.count('conversations.list')).toBe(1);
  expect(d.calls.filter(method => WRITES.includes(method))).toEqual([]);
  const after = view.result.current.chat.model;
  expect(after.subject).toEqual(before.subject);
  expect(after.items).toEqual(before.items);
  expect(after.composer.draft).toBe(draft);
  expect(view.navigate).not.toHaveBeenCalled();
});

it('keeps old recents and adds a confirmed DM on one partial read without disturbing the open group', async () => {
  const current = group(GROUP, 'Open');
  const { d, view } = await open({}, GROUP, [current, direct]);
  const peer = 'user:u.ou_' + 'b'.repeat(32);
  const documentId = 'c.' + 'n'.repeat(26);
  const added = { ...direct, peer, conversationId: documentId, legacyConversationId: 'new-dm', lastMessageAtMs: 4000 };
  const recent = () => view.result.current.recent;
  const ids = () => recent().rows.map(row => row.conversationId);
  const draft = '未发送的群聊草稿';
  await act(async () => { view.result.current.chat.actions.onDraftChange?.(draft); });
  const before = view.result.current.chat.model;
  expect(ids()).toEqual([DIRECT, GROUP]);
  d.calls.length = 0;
  d.world.available = false;
  d.world.rows = [added];
  d.last().emit('groups');
  await pass(500);
  expect(d.count()).toBe(1);
  expect(ids()).toEqual([documentId, DIRECT, GROUP]);
  expect(recent().error).toBe('会话列表可能不完整');
  expect(view.result.current.chat.model.composer.draft).toBe(draft);
  d.world.available = true;
  d.world.rows = [current, direct, added];
  d.last().emit('groups');
  await pass(500);
  expect(d.count()).toBe(2);
  expect(ids()).toEqual([documentId, DIRECT, GROUP]);
  expect(recent().error).toBeNull();
  const after = view.result.current.chat.model;
  expect(after.subject).toEqual(before.subject);
  expect(after.items).toEqual(before.items);
  expect(after.composer.draft).toBe(draft);
  expect(view.navigate).not.toHaveBeenCalled();
  expect(d.calls.filter(method => WRITES.includes(method))).toEqual([]);
});

it('merges a burst into one read and answers notices during a read with exactly one more', async () => {
  const { d, view } = await open();
  d.calls.length = 0;
  for (let i = 0; i < 5; i += 1) { d.last().emit('groups'); await pass(5); }
  await pass(1000);
  expect(d.count()).toBe(1);
  let release!: () => void;
  d.world.hold = new Promise(resolve => { release = resolve; });
  d.last().emit('groups');
  await pass(200);
  expect(d.count()).toBe(2);
  d.world.rows = [direct, group(GROUP, 'Later')];
  for (let i = 0; i < 5; i += 1) d.last().emit('groups');
  await pass(500);
  expect(d.count()).toBe(2);
  d.world.hold = undefined;
  release();
  await pass(1000);
  expect(d.count()).toBe(3);
  expect(listed(view)).toContain('Later');
});

it('reads nothing for agents frames, messages or time', async () => {
  const { d } = await open();
  d.calls.length = 0;
  d.last().emit('agents');
  d.last().emit('history', { conversationId: DIRECT, version: 'v1' });
  await pass(600_000);
  expect(d.count()).toBe(0);
});

it('reads no list for a resync of the open conversation, and once for the groups frame behind it', async () => {
  const { d, view } = await open();
  d.calls.length = 0;
  d.world.rows = [direct, group(GROUP, 'Behind')];
  for (let i = 0; i < 20; i += 1) d.last().emit('reset', { reason: 'resync' });
  await pass(60_000);
  expect(d.count()).toBe(0);
  d.last().emit('groups');
  await pass(500);
  expect(d.count()).toBe(1);
  expect(listed(view)).toContain('Behind');
});

it.each(['gap', 'overflow'] as const)('reads once after a reset for %s, which may stand for a lost groups frame', async reason => {
  const { d, view } = await open();
  d.calls.length = 0;
  d.world.rows = [direct, group(GROUP, 'Lost')];
  d.last().emit('reset', { reason });
  await pass(500);
  expect(d.count()).toBe(1);
  expect(listed(view)).toContain('Lost');
});

it.each(['reconnect', 'return'] as const)('reads once after a %s and sees the change made meanwhile', async how => {
  const { d, view } = await open();
  d.calls.length = 0;
  d.world.rows = [direct, group(GROUP, 'Meanwhile')];
  if (how === 'reconnect') d.last().end();
  else {
    show('hidden');
    await pass(120_000);
    expect(d.count()).toBe(0);
    show('visible');
  }
  await pass(1500);
  expect(d.count()).toBe(1);
  expect(listed(view)).toContain('Meanwhile');
});

it('keeps the list when the reread fails and follows the next notice', async () => {
  const { d, view } = await open({}, DIRECT, [direct, group(GROUP, 'Kept')]);
  d.world.fail = true;
  d.last().emit('groups');
  await pass(1000);
  expect(listed(view)).toContain('Kept');
  d.calls.length = 0;
  await pass(600_000);
  expect(d.count()).toBe(0);
  d.world.fail = false;
  d.world.rows = [direct, group(GROUP, 'Kept'), group(OTHER, 'Next')];
  d.last().emit('groups');
  await pass(1000);
  expect(listed(view)).toEqual(expect.arrayContaining(['Kept', 'Next']));
});

it('rereads the members of the open group in the background once they were read', async () => {
  const { d, view } = await open({}, GROUP, [group(GROUP, 'Open')]);
  d.calls.length = 0;
  d.last().emit('groups');
  await pass(1000);
  expect(d.count('conversations.get')).toBe(0);
  await act(async () => { view.result.current.chat.actions.onMentionsNeeded?.(); });
  await pass(100);
  d.calls.length = 0;
  d.last().emit('groups');
  d.last().emit('groups');
  await pass(1000);
  expect(d.count('conversations.get')).toBe(1);
  view.rerender({ route: { page: 'chat', conversationId: DIRECT } });
  await pass(1000);
  d.calls.length = 0;
  d.last().emit('groups');
  await pass(1000);
  expect(d.count('conversations.get')).toBe(0);
});

const asked = (d: ReturnType<typeof daemon>) => d.streams.map(({ params }) => ['agents', 'groups'].filter(key => key in params).join('+'));

it('gives up only groups on a daemon that knows agents and not groups', async () => {
  const { d } = await open({ refuse: params => 'groups' in params });
  expect(asked(d)).toContain('agents+groups');
  expect(d.last().params).toEqual({ conversationId: DIRECT, agents: true });
  const refused = asked(d).filter(name => name.includes('groups')).length;
  d.last().end();
  await pass(3000);
  expect(d.last().params).toEqual({ conversationId: DIRECT, agents: true });
  expect(asked(d).filter(name => name.includes('groups'))).toHaveLength(refused);
  d.calls.length = 0;
  d.last().emit('reset', { reason: 'resync' });
  await pass(1000);
  expect(d.count()).toBe(0);
});

it('gives up both on a daemon that knows neither and keeps the stream', async () => {
  const { d } = await open({ refuse: params => 'agents' in params || 'groups' in params });
  expect(d.last().params).toEqual({ conversationId: DIRECT });
  expect(d.last().signal.aborted).toBe(false);
  const opened = d.streams.length;
  d.last().end();
  await pass(3000);
  expect(asked(d).slice(opened)).toEqual(['']);
});

it('asks for everything again when every form was refused, so the parameters were not the reason', async () => {
  const d = daemon({ refuse: (_params, count) => count < 3 });
  askForChangeFrames(d.connection);
  await pass(10_000);
  expect(asked(d)).toEqual(['agents+groups', 'agents', '', 'agents+groups']);
});

it.each([1, 2])('still hears groups when %i refusals were about the caller, not the parameters', async refusals => {
  const { d, view } = await open({ refuse: (_params, count) => count < refusals, refusal: 'refused' }, GROUP, [direct]);
  await pass(10_000);
  expect(new Set(asked(d))).toEqual(new Set(['agents+groups']));
  d.world.rows = [direct, group(GROUP, 'Added now')];
  d.last().emit('groups');
  await pass(1000);
  expect(listed(view)).toContain('Added now');
});

it('asks for groups again for the next conversation when the first one was the bad request', async () => {
  const d = daemon({ refuse: params => params.conversationId === DIRECT });
  askForChangeFrames(d.connection);
  d.connection.watchHistory?.(DIRECT, () => {});
  await pass(100);
  expect(d.streams.map(({ params }) => params)).toEqual([{ conversationId: DIRECT, agents: true, groups: true }]);
  d.connection.watchHistory?.(GROUP, () => {});
  await pass(3000);
  expect(d.last().params).toEqual({ conversationId: GROUP, agents: true, groups: true });
  d.last().end();
  await pass(3000);
  expect(d.last().params).toEqual({ conversationId: GROUP, agents: true, groups: true });
});

it('follows the other groups while the open one refuses this reader', async () => {
  const { d, view } = await open({ refuse: params => params.conversationId === GROUP, refusal: 'refused' }, DIRECT, [direct, group(GROUP, 'Closed')]);
  d.world.denied = GROUP;
  view.rerender({ route: { page: 'chat', conversationId: GROUP } });
  await pass(3000);
  expect(d.streams.some(({ params }) => params.conversationId === GROUP)).toBe(true);
  expect(d.last().params).toEqual({ agents: true, groups: true });
  d.world.rows = [direct, group(GROUP, 'Closed'), group(OTHER, 'Elsewhere')];
  d.last().emit('groups');
  await pass(1000);
  expect(listed(view)).toContain('Elsewhere');
});

it.each([1000, 5000])('opens the document retained by a partial directory with timestamp %i', async timestamp => {
  const peer = 'user:u.ou_aaaaaaaaaaaaaaaa';
  const recent = { peer, documentId: DIRECT, conversationId: 'direct-1', lastMessageAtMs: 3000 };
  const incoming = { ...recent, documentId: 'c.' + 'e'.repeat(26), lastMessageAtMs: timestamp };
  let first = true;
  const reads: string[] = [];
  const controller = new ConnectedChatController({
    identity: 'u.ou_bbbbbbbbbbbbbbbb', includeGroups: true,
    conversations: async () => ({ participant: ALICE, entries: [first ? recent : incoming],
      recordAvailable: first, groups: [], nextCursor: null }),
    targets: async kind => kind === 'agent' ? [] : [{ targetKind: 'user', actor: peer, targetUri: peer, displayName: 'Member',
      status: 'unknown', deliverable: true, orgs: ['org'] }],
    history: async id => { reads.push(id); return { entries: [], nextCursor: null }; },
  });
  await controller.start();
  first = false;
  await controller.refreshDirectory();
  const expected = timestamp > recent.lastMessageAtMs ? incoming : recent;
  expect(controller.getSnapshot().sessions).toEqual([expected]);
  controller.select(peer);
  await vi.advanceTimersByTimeAsync(0);
  expect(reads).toEqual([expected.documentId]);
  controller.deselect();
});

it('merges another DM when a partial background lookup answers the only notice', async () => {
  const peer = 'user:u.ou_aaaaaaaaaaaaaaaa';
  const incoming = { peer: 'user:u.ou_cccccccccccccccc', documentId: DIRECT, conversationId: 'new-dm', lastMessageAtMs: 4000 };
  let first = true;
  const conversations = vi.fn(async () => ({
    participant: ALICE, entries: first ? [] : [incoming],
    recordAvailable: first, groups: [], nextCursor: null,
  }));
  const controller = new ConnectedChatController({
    identity: 'u.ou_bbbbbbbbbbbbbbbb', includeGroups: true, conversations,
    targets: async kind => kind === 'agent' ? [] : [{ targetKind: 'user', actor: peer, targetUri: peer, displayName: 'Member',
      status: 'unknown', deliverable: true, orgs: ['org'] }],
    history: async () => ({ entries: [], nextCursor: null }),
  });
  await controller.start();
  first = false;
  controller.select(peer);
  controller.setDraft(peer, '待发送');
  await vi.advanceTimersByTimeAsync(1990);
  expect(conversations).toHaveBeenCalledTimes(1);
  const before = controller.getSnapshot();
  controller.directoryChanged();
  await vi.advanceTimersByTimeAsync(100);
  expect(conversations).toHaveBeenCalledTimes(2);
  const after = controller.getSnapshot();
  expect(after.sessions).toEqual([incoming]);
  expect(after.conversationTargetIds).toContain(incoming.peer);
  expect(after.groupsUnknown).toBe(true);
  expect(after.activeTargetId).toBe(peer);
  expect(after.entries[peer]).toEqual(before.entries[peer]);
  expect(after.drafts[peer]).toBe('待发送');
  controller.deselect();
});

it('adds and renames confirmed groups on one partial read and reconciles on a full read', async () => {
  const kept = group('g.' + 'k'.repeat(26), 'Kept');
  const { d, view } = await open({}, DIRECT, [direct, kept, group(GROUP, 'Old')]);
  await act(async () => { view.result.current.chat.actions.onDraftChange?.('未发送'); });
  const before = view.result.current.chat.model;
  d.calls.length = 0;
  d.world.available = false;
  d.world.rows = [group(GROUP, 'Renamed'), group(OTHER, 'Added')];
  d.last().emit('groups');
  await pass(500);
  expect(d.count()).toBe(1);
  const titles = () => listed(view).filter(title => ['Kept', 'Old', 'Renamed', 'Added'].includes(title)).sort();
  expect(titles()).toEqual(['Added', 'Kept', 'Renamed']);
  expect(view.result.current.recent.error).toBe('会话列表可能不完整');
  expect(view.result.current.chat.model.subject).toEqual(before.subject);
  expect(view.result.current.chat.model.composer.draft).toBe('未发送');
  d.world.available = true;
  d.world.rows = [direct, group(GROUP, 'Renamed'), group(OTHER, 'Added')];
  d.last().emit('groups');
  await pass(500);
  expect(d.count()).toBe(2);
  expect(titles()).toEqual(['Added', 'Renamed']);
  expect(view.result.current.recent.error).toBeNull();
  expect(view.navigate).not.toHaveBeenCalled();
});

it('reads the list again when the lookup that began after a notice was dropped with its page', async () => {
  const peer = 'user:u.ou_aaaaaaaaaaaaaaaa';
  let release: (() => void) | undefined;
  const conversations = vi.fn(async () => {
    if (conversations.mock.calls.length === 2) await new Promise<void>(resolve => { release = resolve; });
    return { participant: ALICE, entries: [], groups: [], nextCursor: null };
  });
  const controller = new ConnectedChatController({
    identity: 'u.ou_bbbbbbbbbbbbbbbb', includeGroups: true, conversations,
    targets: async kind => kind === 'agent' ? [] : [{ targetKind: 'user', actor: peer, targetUri: peer, displayName: 'Member',
      status: 'unknown', deliverable: true, orgs: ['org'] }],
    history: async () => ({ entries: [], nextCursor: null }),
  });
  await controller.start();
  controller.select(peer);
  await vi.advanceTimersByTimeAsync(1990);
  expect(conversations).toHaveBeenCalledTimes(1);
  controller.directoryChanged();
  await vi.advanceTimersByTimeAsync(10);
  expect(conversations).toHaveBeenCalledTimes(2);
  controller.deselect();
  release?.();
  await vi.advanceTimersByTimeAsync(1000);
  expect(conversations).toHaveBeenCalledTimes(3);
  await vi.advanceTimersByTimeAsync(60_000);
  expect(conversations).toHaveBeenCalledTimes(3);
});

it('keeps a waiting reread for the recent list when a chat page with no open conversation closes', async () => {
  const d = daemon();
  askForChangeFrames(d.connection);
  const capabilities = createConnectedGuiCapabilities(d.connection);
  const recent = renderHook(() => useConversationDirectory({ capabilities }));
  const chat = renderHook(() => useChatController({ capabilities, route: {}, navigate: vi.fn() }));
  await pass(3000);
  d.world.rows = [direct, group(OTHER, 'New while leaving')];
  d.last().emit('groups');
  const opened = d.streams.length;
  chat.unmount();
  await pass(1000);
  expect(recent.result.current.rows.map(row => row.title)).toContain('New while leaving');
  expect(d.streams).toHaveLength(opened);
  d.last().emit('groups');
  d.calls.length = 0;
  recent.unmount();
  await pass(1000);
  expect(d.count()).toBe(0);
});

it('asks only for what the catalog lets this page read', async () => {
  const d = daemon({ methods: ['agent.list'] });
  askForChangeFrames(d.connection);
  await pass(1000);
  expect(asked(d)).toEqual(['agents']);
  const e = daemon({ methods: ['conversations.list'] });
  askForChangeFrames(e.connection);
  await pass(1000);
  expect(asked(e)).toEqual(['groups']);
});

it('asks for groups on a connection nobody prepared, such as the phone, only where the watch is handed out', async () => {
  const older = daemon({ methods: METHODS });
  page(createConnectedGuiCapabilities(older.connection), { page: 'chat', conversationId: DIRECT });
  expect(createConnectedGuiCapabilities(older.connection).watchGroupList).toBeUndefined();
  const newer = daemon();
  page(createConnectedGuiCapabilities(newer.connection), { page: 'chat', conversationId: DIRECT });
  await pass(3000);
  expect(asked(older).some(name => name.includes('groups'))).toBe(false);
  expect(asked(newer).at(-1)).toContain('groups');
});

it('keeps a phone, which no session check supervises, informed after a lost stream and the background, until it stops watching', async () => {
  const d = daemon({ supervised: false });
  const notified = vi.fn();
  const stop = createConnectedGuiCapabilities(d.connection).watchGroupList!(notified);
  await pass(1000);
  notified.mockClear();
  d.last().emit('groups');
  expect(notified).toHaveBeenCalledTimes(1);
  const before = d.streams.length;
  d.last().end();
  await pass(60_000);
  expect(d.streams.length).toBeGreaterThan(before);
  expect(asked(d).at(-1)).toContain('groups');
  expect(notified).toHaveBeenCalledTimes(2);
  show('hidden');
  await pass(1000);
  const away = d.streams.length;
  expect(d.last().signal.aborted).toBe(true);
  show('visible');
  await pass(1000);
  expect(d.streams.length).toBe(away + 1);
  expect(asked(d).at(-1)).toContain('groups');
  expect(notified).toHaveBeenCalledTimes(3);
  stop();
  d.last().emit('groups');
  expect(notified).toHaveBeenCalledTimes(3);
});
