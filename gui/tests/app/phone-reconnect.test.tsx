import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { MobileShellRoot, type MobileConnectedRenderProps, type MobileShellBridge, type MobileShellState } from '../../src/app/backend';
import { GroupSendController, createGroupPostApiFromClient } from '../../src/features/chat-channels';

const host = { targetHost: 'h.aaaaaaaaaaaaaaaaaaaaaaaaaa', label: '工作电脑', port: 7448, active: true, paired: true };
const other = { ...host, targetHost: 'h.bbbbbbbbbbbbbbbbbbbbbbbbbb', active: false };
const api = ['daemon.status', 'conversations.history', 'conversations.post'].map(name => ({
  name, callable: true, state: 'available', mutates: name === 'conversations.post',
}));
const connected = (generation = '1:1', ownerScope = 'user:alice', bindingScope = 'one') => ({
  status: 'connected', targetHost: host.targetHost, hosts: [host], bindingScope,
  descriptor: {
    interfaceVersion: 1, driver: 'daemon', phase: 'ready', generation, ownerScope, ownerName: '测试账号',
    catalogDigest: 'sha256:' + 'a'.repeat(64), daemonVersion: '0.5.7', methods: api, verifiedWrites: ['conversations.post'],
  },
} as const);
const offline = {
  status: 'disconnected', targetHost: host.targetHost, hosts: [{ ...host, active: false }],
  error: { code: 'IPC_TIMEOUT', dispatch: 'not-dispatched', message: 'offline' },
} as const;
const group = 'g.test';
const pending = '离线前尚未提交的留稿';
const address = ['group', group] as const;
const peer = ['direct', 'agent:a', 'turn'] as const;
const wake = () => window.dispatchEvent(new Event('pageshow'));

function launch(initial: MobileShellState = connected(), streams: Partial<MobileShellBridge> = {}) {
  let state = initial;
  let active!: MobileConnectedRenderProps;
  const history = ['p0'];
  const posted: unknown[] = [];
  const invoke = vi.fn(async (_host: string, _generation: string, method: string, params: object) => {
    if (state.status === 'disconnected') throw state.error;
    if (method === 'conversations.history') return { entries: history.map(messageId => ({ messageId })) };
    if (method === 'conversations.post') {
      posted.push(params);
      return {
        ok: true, operationId: Reflect.get(params, 'idempotencyKey'), conversationId: group, messageId: 'm1',
        deliveries: [{ accepted: true, target: group, messageId: 'm1' }],
      };
    }
    return { running: true };
  });
  const connectHost = vi.fn(async (_target: string): Promise<MobileShellState> => state = connected('2:2'));
  const bridge: MobileShellBridge = {
    shellState: vi.fn(async () => state),
    importIntro: vi.fn(), startPairing: vi.fn(), pollPairing: vi.fn(),
    switchHost: vi.fn(), connectHost, invoke: invoke as MobileShellBridge['invoke'],
    disconnectHost: vi.fn(async () => state = {
      ...offline, error: { ...offline.error, code: 'DISCONNECTED' },
    }),
    ...streams,
  };
  render(<MobileShellRoot bridge={bridge} renderConnected={props => {
    active = props;
    return <div>{props.connection.descriptor.generation}</div>;
  }} />);
  return {
    active: () => active,
    getStore() {
      const store = active.chatDrafts!.store;
      store.confirmOwner('user:op');
      store.allow([{ peer: peer[1], conversationId: peer[2] }], [{ conversationId: group }]);
      return store;
    },
    async lose(next: MobileShellState = offline) {
      state = next;
      await act(async () => {
        await expect(active.connection.client.daemon.status({})).rejects.toMatchObject({ code: 'IPC_TIMEOUT' });
      });
      await screen.findByText('尚未连接到目标电脑');
    },
    set(next: MobileShellState) { state = next; },
    connectHost, posted, history, invoke,
  };
}

afterEach(() => { vi.useRealTimers(); });

it('holds a phone group draft offline, reads missing ids and sends once only after the user acts', async () => {
  const shell = launch();
  await screen.findByText('1:1');
  const before = shell.active();
  const readIds = async () => (await shell.active().connection.client.conversations.history({ conversationId: group }))
    .entries.map(row => row.messageId);
  expect(await readIds()).toEqual(['p0']);
  before.onRouteChange?.({ page: 'chat', conversationId: group });
  const old = shell.getStore();
  old.groupAccess(group, 'join-1', true);
  old.confirmConversation(address, 'team', group);
  old.save(address, pending);
  await shell.lose();
  expect(screen.getByRole('alert')).toHaveTextContent(/工作电脑.*测试账号/);
  expect(screen.queryByText('1:1')).toBeNull();
  await expect(before.connection.client.daemon.status({})).rejects.toMatchObject({ code: 'BACKEND_CONNECTION_RETIRED' });
  shell.history.push('p1', 'p2', 'p3');
  fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
  await screen.findByText('2:2');
  expect(shell.active().initialRoute).toEqual({ page: 'chat', conversationId: group });
  const current = shell.getStore();
  expect(current.read(address)).toBeUndefined();
  current.groupAccess(group, 'join-1', true);
  expect(current.read(address)).toBeUndefined();
  expect(await readIds()).toEqual(['p0', 'p1', 'p2', 'p3']);
  current.confirmConversation(address, 'team', group);
  old.save(address, 'late draft');
  const chat = new GroupSendController({
    draftStore: current, identity: 'user:alice',
    post: createGroupPostApiFromClient(shell.active().connection.client),
  });
  chat.restore(group);
  expect(chat.getSnapshot().drafts[group]).toBe(pending);
  expect(shell.posted).toEqual([]);
  await Promise.all([chat.send(group, pending), chat.send(group, pending)]);
  expect(shell.posted).toEqual([expect.objectContaining({ message: pending, conversationId: group })]);
  expect(current.read(address)).toBeUndefined();
});

it.each(['revoked', 'removed', 'another root'])('forgets a linked topic when the root is %s', async reason => {
  const shell = launch();
  await screen.findByText('1:1');
  const store = shell.getStore();
  const topic = 'g.child';
  const topicAddress = ['group', topic] as const;
  store.allow([], [{ conversationId: group }, { conversationId: topic }]);
  store.groupAccess(group, 'join-1', true);
  store.linkGroup(topic, group);
  store.confirmConversation(topicAddress, 'team', topic);
  store.save(topicAddress, pending);
  const chat = new GroupSendController({
    draftStore: store, identity: 'user:alice',
    post: createGroupPostApiFromClient(shell.active().connection.client),
  });
  chat.restore(topic);
  expect(chat.getSnapshot().drafts[topic]).toBe(pending);
  if (reason === 'revoked') store.groupAccess(group, undefined, false);
  if (reason === 'removed') store.allow([], [{ conversationId: topic }]);
  if (reason === 'another root') store.linkGroup(topic, 'g.other');
  expect(store.read(topicAddress)).toBeUndefined();
  expect(chat.getSnapshot().drafts[topic]).toBeUndefined();
});

it('keeps phone text unavailable until the paired account confirms its local owner', async () => {
  const shell = launch();
  await screen.findByText('1:1');
  const store = shell.getStore();
  store.confirmOwner('user:op');
  store.confirmConversation(peer, 'team', 'c.1');
  store.save(peer, pending);
  await shell.lose();
  fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
  await screen.findByText('2:2');
  const current = shell.getStore();
  current.confirmOwner('user:op');
  current.confirmConversation(peer, 'team', 'c.1');
  expect(current.read(peer)?.text).toBe(pending);
  current.confirmOwner(undefined);
  expect(current.read(peer)).toBeUndefined();
  expect(shell.posted).toEqual([]);
});

const opaque = 'u.00000000-0000-4000-8000-000000000005';
it.each([undefined, opaque, `user:${opaque}`, opaque.slice(2)])('never shows an account key offline when ownerName is %s', async ownerName => {
  const next = connected('1:1', opaque);
  const shell = launch({ ...next, descriptor: { ...next.descriptor, ownerName } });
  await screen.findByText('1:1');
  await shell.lose();
  expect(screen.getByRole('alert')).toHaveTextContent(/工作电脑.*账号 我/);
  expect(document.body).not.toHaveTextContent(opaque.slice(2));
});

it.each(['member', 'org', 'document', 'binding', 'owner', 'missing', 'same'])('rechecks %s before restoring private text', async change => {
  const shell = launch();
  await screen.findByText('1:1');
  const store = shell.getStore();
  store.groupAccess(group, 'join-1', true);
  store.confirmConversation(address, 'team', group);
  store.confirmConversation(peer, 'team', 'c.1');
  store.save(address, pending);
  store.save(peer, 'private');
  await shell.lose();
  const next = connected('2:2', change === 'owner' ? 'user:other' : undefined, change === 'binding' ? 'two' : undefined);
  shell.connectHost.mockResolvedValueOnce(change === 'missing' ? { ...next, bindingScope: undefined } : next);
  fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
  await screen.findByText('2:2');
  if (change === 'missing') {
    expect(shell.active().chatDrafts).toBeUndefined();
    return;
  }
  const current = shell.getStore();
  const org = change === 'org' ? 'other' : 'team';
  current.groupAccess(group, change === 'member' ? 'join-2' : 'join-1', true);
  current.confirmConversation(address, org, group);
  current.confirmConversation(peer, org, change === 'document' ? 'c.2' : 'c.1');
  expect(current.read(address)?.text).toBe(['document', 'same'].includes(change) ? pending : undefined);
  expect(current.read(peer)?.text).toBe(['member', 'same'].includes(change) ? 'private' : undefined);
  expect(shell.posted).toEqual([]);
});

it.each(['same', 'revoked before', 'revoked after', 'revoked on resume', 'refused', 'late', 'new member', 'new org', 'new doc', 'new pairing'])(
  'hands off only the verified send that never started (%s)', async scenario => {
    const shell = launch();
    await screen.findByText('1:1');
    const old = shell.getStore();
    old.groupAccess(group, 'join-1', true);
    old.confirmConversation(address, 'team', group);
    old.save(address, pending);
    const settle = old.sending(address);
    await shell.lose();
    if (scenario === 'revoked before') old.groupAccess(group, undefined, false);
    if (scenario !== 'late') settle(scenario === 'refused' ? 'refused' : 'not-started');
    if (scenario === 'revoked after') old.groupAccess(group, undefined, false);
    old.save(address, 'stale input');
    expect(old.read(address)).toBeUndefined();
    if (scenario === 'new pairing') shell.connectHost.mockResolvedValueOnce(connected('2:2', 'user:alice', 'two'));
    fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
    await screen.findByText('2:2');
    const current = shell.getStore();
    expect(current.read(address)).toBeUndefined();
    if (scenario === 'revoked on resume') {
      current.groupAccess(group, undefined, false);
      current.allow([], [{ conversationId: group }]);
    }
    current.groupAccess(group, scenario === 'new member' ? 'join-2' : 'join-1', true);
    expect(current.read(address)).toBeUndefined();
    current.confirmConversation(address, scenario === 'new org' ? 'other' : 'team', scenario === 'new doc' ? 'other' : group);
    settle('not-started');
    expect(current.read(address)?.text).toBe(scenario === 'same' ? pending : undefined);
    expect(shell.posted).toEqual([]);
  },
);

it('checks the live connection on wake, serializes retries with backoff and never resends an uncertain write', async () => {
  const shell = launch();
  await screen.findByText('1:1');
  const store = shell.getStore();
  store.confirmConversation(peer, 'team', 'c.1');
  store.save(peer, 'already submitted');
  const settle = store.sending(peer);
  shell.set(offline);
  await act(async () => { wake(); });
  expect(shell.invoke).toHaveBeenCalledTimes(1);
  expect(screen.getByRole('alert')).toHaveTextContent('工作电脑');
  vi.useFakeTimers();
  shell.connectHost.mockRejectedValueOnce(offline.error);
  await act(async () => { wake(); wake(); });
  expect(shell.connectHost).toHaveBeenCalledTimes(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(3_000); });
  expect(shell.connectHost).toHaveBeenCalledTimes(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(3_000); });
  expect(shell.connectHost).toHaveBeenCalledTimes(2);
  expect(screen.getByText('2:2')).toBeInTheDocument();
  const current = shell.getStore();
  current.confirmConversation(peer, 'team', 'c.1');
  settle('refused');
  expect(current.read(peer)).toBeUndefined();
  expect(shell.posted).toEqual([]);
});

function limitedPhone(generation = '1:1', stream = false) {
  const session = connected(generation);
  return {
    ...session,
    descriptor: {
      ...session.descriptor, capabilities: stream ? ['server-stream'] : [],
      methods: [
        ...api.map(method => method.name === 'daemon.status' ? { ...method, state: 'incompatible', callable: false } : method),
        { name: 'daemon.subscribe', state: 'available', callable: true, mutates: false, mode: 'server-stream' as const },
      ],
    },
    skewNotice: { kind: 'method-incompatible', disabledMethods: ['daemon.status'], message: '状态查询暂不可用' },
  };
}

it('refreshes the catalog for an ordinary status read outside phone verification', async () => {
  const shell = launch();
  await screen.findByText('1:1');
  const before = shell.active().connection;
  shell.set(limitedPhone('updated'));
  const mismatch = { ...offline.error, code: 'VERSION_MISMATCH' };
  shell.invoke.mockRejectedValueOnce(mismatch);
  await act(async () => {
    await expect(before.client.daemon.status({})).rejects.toMatchObject(mismatch);
  });
  await screen.findByText('updated');
  expect(shell.active().connection.methodAccess('daemon.status', {}).available).toBe(false);
  expect(shell.connectHost).not.toHaveBeenCalled();
  expect(shell.posted).toEqual([]);
});

it.each(['wake', 'stream end'].flatMap(reason => [
  { reason, order: 'known', code: '' },
  { reason, order: 'snapshot first', code: 'VERSION_MISMATCH' },
  { reason, order: 'snapshot first', code: 'METHOD_INCOMPATIBLE' },
  { reason, order: 'error first', code: 'VERSION_MISMATCH' },
  { reason, order: 'error first', code: 'METHOD_INCOMPATIBLE' },
]))('holds a scoped draft when status is disabled on $reason ($order $code) until a fresh handshake', async ({ reason, order, code }) => {
  let finish!: () => void;
  const end = new Promise<null>(resolve => { finish = () => resolve(null); });
  const streamRead = vi.fn(() => new Promise<null>(() => {})).mockReturnValueOnce(end);
  const limited = limitedPhone('1:1', true);
  const initial = !code ? limited : {
    ...connected(),
    descriptor: { ...limited.descriptor, methods: [...api, limited.descriptor.methods.at(-1)!] },
  };
  const shellState = vi.fn<MobileShellBridge['shellState']>().mockResolvedValueOnce(initial);
  let release!: () => void;
  if (order === 'error first') {
    shellState.mockReturnValueOnce(new Promise(resolve => { release = () => resolve(limitedPhone('local')); }));
  } else shellState.mockResolvedValueOnce(limitedPhone('local'));
  const shell = launch(initial, {
    shellState, streamRead, streamOpen: async () => 'handle', streamClose: vi.fn(async () => {}),
  });
  await waitFor(() => expect(streamRead).toHaveBeenCalled());
  const before = shell.active().connection;
  shell.active().onRouteChange?.({ page: 'chat', conversationId: group });
  const old = shell.getStore();
  old.groupAccess(group, 'join-1', true);
  old.confirmConversation(address, 'team', group);
  old.save(address, pending);
  expect(old.read(address)?.text).toBe(pending);
  if (code) shell.invoke.mockRejectedValueOnce({ ...offline.error, code });
  vi.useFakeTimers();
  await act(async () => {
    if (reason === 'wake') wake();
    else finish();
  });
  expect(screen.getByRole('alert')).toHaveTextContent('请重新连接以核实配对');
  expect(screen.queryByText('1:1')).toBeNull();
  expect(screen.queryByText('local')).toBeNull();
  expect(shell.invoke).toHaveBeenCalledTimes(code ? 1 : 0);
  expect(shellState).toHaveBeenCalledTimes(2);
  expect(old.read(address)).toBeUndefined();
  await expect(before.client.conversations.post({
    conversationId: group, message: pending, summary: pending, idempotencyKey: 'attempt',
  })).rejects.toMatchObject({ code: 'BACKEND_CONNECTION_RETIRED', dispatch: 'not-dispatched' });
  if (order === 'error first') await act(async () => { release(); });
  expect(screen.queryByText('local')).toBeNull();
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
  expect(shell.connectHost).not.toHaveBeenCalled();
  await act(async () => { wake(); });
  expect(shell.connectHost).not.toHaveBeenCalled();
  expect(shell.posted).toEqual([]);
  vi.useRealTimers();
  shell.connectHost.mockResolvedValueOnce(limitedPhone('2:2', true));
  fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
  await screen.findByText('2:2');
  await waitFor(() => expect(streamRead).toHaveBeenCalledTimes(2));
  expect(shell.active().initialRoute).toEqual({ page: 'chat', conversationId: group });
  const current = shell.getStore();
  current.groupAccess(group, 'join-1', true);
  expect(current.read(address)).toBeUndefined();
  current.confirmConversation(address, 'team', group);
  expect(current.read(address)?.text).toBe(pending);
  const chat = new GroupSendController({
    draftStore: current, identity: 'user:alice',
    post: createGroupPostApiFromClient(shell.active().connection.client),
  });
  chat.restore(group);
  expect(shell.posted).toEqual([]);
  await chat.send(group, chat.getSnapshot().drafts[group]);
  expect(shell.posted).toEqual([expect.objectContaining({ message: pending })]);
  expect(shell.connectHost).toHaveBeenCalledExactlyOnceWith(host.targetHost);
});

it.each([
  { code: 'CALLER_NOT_AUTHORIZED', revoked: true },
  { code: 'VERSION_MISMATCH', revoked: true },
  { code: 'VERSION_MISMATCH', versionMismatch: { clientVersion: 1, daemonVersion: 2, upgradeSide: 'mobile' } },
])('clears the draft on confirmed loss of access or protocol conflict at the first status probe (%j)', async failure => {
  const shell = launch();
  await screen.findByText('1:1');
  const old = shell.getStore();
  old.confirmConversation(peer, 'team', 'c.1');
  old.save(peer, pending);
  expect(old.read(peer)?.text).toBe(pending);
  shell.invoke.mockRejectedValueOnce({ ...offline.error, ...failure });
  await act(async () => { wake(); });
  expect(old.read(peer)).toBeUndefined();
  if (failure.versionMismatch) expect(screen.getByText('协议主版本不兼容')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '管理或配对电脑' }));
  fireEvent.click(screen.getByRole('button', { name: '连接' }));
  await screen.findByText('2:2');
  const current = shell.getStore();
  current.confirmConversation(peer, 'team', 'c.1');
  expect(current.read(peer)).toBeUndefined();
  expect(shell.posted).toEqual([]);
});

it('refuses to restore a local intro snapshot when status is disabled', async () => {
  const importIntro = vi.fn(async () => limitedPhone('local'));
  const shell = launch(limitedPhone(), { importIntro });
  await screen.findByText('1:1');
  const old = shell.getStore();
  old.confirmConversation(peer, 'team', 'c.1');
  old.save(peer, pending);
  expect(old.read(peer)?.text).toBe(pending);
  await act(async () => { wake(); });
  fireEvent.click(screen.getByRole('button', { name: '管理或配对电脑' }));
  fireEvent.click(screen.getByText('手动配对'));
  fireEvent.change(screen.getByLabelText('引介码 JSON'), { target: { value: '{"v":1}' } });
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '导入引介码' })); });
  expect(importIntro).toHaveBeenCalledOnce();
  expect(screen.queryByRole('button', { name: '返回当前会话' })).toBeNull();
  expect(shell.connectHost).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '连接' }));
  await screen.findByText('2:2');
  const current = shell.getStore();
  current.confirmConversation(peer, 'team', 'c.1');
  expect(current.read(peer)?.text).toBe(pending);
  expect(shell.posted).toEqual([]);
});

it.each(['binding', 'owner', 'revoked', 'snapshot'])('clears a held phone draft when status is disabled and %s changes', async reason => {
  const shell = launch(limitedPhone());
  await screen.findByText('1:1');
  const old = shell.getStore();
  old.confirmConversation(peer, 'team', 'c.1');
  old.save(peer, pending);
  expect(old.read(peer)?.text).toBe(pending);
  if (reason === 'snapshot') shell.set(connected('local', undefined, 'other'));
  await act(async () => { wake(); });
  if (reason === 'snapshot') {
    await screen.findByText('配对并连接目标电脑');
    expect(screen.queryByText('local')).toBeNull();
  } else {
    await screen.findByRole('alert');
    if (reason === 'revoked') {
      shell.connectHost.mockRejectedValueOnce({ ...offline.error, code: 'CALLER_NOT_AUTHORIZED', revoked: true });
    } else {
      shell.connectHost.mockResolvedValueOnce(connected('2:2', reason === 'owner' ? 'user:b' : undefined,
        reason === 'binding' ? 'other' : undefined));
    }
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重新连接' })); });
    if (reason !== 'revoked') {
      await screen.findByText('2:2');
      await shell.lose();
    }
  }
  shell.connectHost.mockResolvedValueOnce(connected('3:3'));
  fireEvent.click(screen.getByRole('button', { name: reason === 'snapshot' ? '连接' : '重新连接' }));
  await screen.findByText('3:3');
  const current = shell.getStore();
  current.confirmConversation(peer, 'team', 'c.1');
  expect(current.read(peer)).toBeUndefined();
  expect(shell.posted).toEqual([]);
});

it('checks a closed subscription against the computer before waiting to reconnect', async () => {
  let finish!: () => void;
  const end = new Promise<null>(resolve => { finish = () => resolve(null); });
  const streamRead = vi.fn(() => end);
  const shell = launch({
    ...connected(), descriptor: {
      ...connected().descriptor, capabilities: ['server-stream'],
      methods: [...api, { name: 'daemon.subscribe', state: 'available', callable: true, mutates: false, mode: 'server-stream' }],
    },
  }, { streamRead, streamOpen: async () => 'handle', streamClose: vi.fn(async () => {}) });
  await waitFor(() => expect(streamRead).toHaveBeenCalled());
  shell.set(offline);
  await act(async () => { finish(); });
  await waitFor(() => expect(shell.invoke).toHaveBeenCalledWith(host.targetHost, '1:1', 'daemon.status', {}));
  await screen.findByRole('alert');
  expect(shell.posted).toEqual([]);
});

it('keeps the disconnected desktop unmounted when disconnect fails', async () => {
  const shell = launch(connected(), { disconnectHost: async () => { throw offline.error; } });
  await screen.findByText('1:1');
  await act(async () => shell.active().capabilities.hostLink!.disconnect());
  expect(screen.queryByText('1:1')).toBeNull();
  expect(screen.getByRole('alert')).toHaveTextContent('offline');
  await act(async () => { wake(); });
  expect(shell.connectHost).not.toHaveBeenCalled();
});

it.each(['owner', 'binding', 'disconnectFailure'])('leaves an automatically reconnected %s mismatch unmounted', async mismatch => {
  const shell = launch(connected(), mismatch === 'disconnectFailure'
    ? { disconnectHost: async () => { throw offline.error; } } : {});
  await screen.findByText('1:1');
  await shell.lose();
  shell.connectHost.mockResolvedValueOnce(connected('2:2', mismatch !== 'binding' ? 'user:b' : undefined,
    mismatch === 'binding' ? 'other' : undefined));
  await act(async () => { wake(); });
  expect(screen.getByText('配对并连接目标电脑')).toBeInTheDocument();
  expect(screen.queryByText('2:2')).toBeNull();
  expect(shell.posted).toEqual([]);
});

it.each(['pairing', 'stopped', 'revoked'])('hides the old conversation on a failed foreground check (%s)', async reason => {
  const shell = launch();
  await screen.findByText('1:1');
  if (reason === 'pairing') shell.invoke.mockRejectedValueOnce({ ...offline.error, code: 'PAIRING_REQUIRED' });
  if (reason === 'stopped') shell.invoke.mockResolvedValueOnce({ running: false });
  if (reason === 'revoked') shell.set({ ...connected(), hosts: [{ ...host, paired: false }] });
  await act(async () => { wake(); });
  expect(screen.queryByText('1:1')).toBeNull();
  expect(shell.posted).toEqual([]);
  if (reason !== 'stopped') {
    await act(async () => { wake(); });
    expect(shell.connectHost).not.toHaveBeenCalled();
  }
});

it.each(['automatic', 'manual'])('serializes a %s retry behind a delayed stale snapshot', async mode => {
  let release!: () => void;
  const delayed = new Promise<MobileShellState>(resolve => { release = () => resolve(connected()); });
  const shellState = vi.fn().mockResolvedValueOnce(connected()).mockReturnValueOnce(delayed);
  const shell = launch(connected(), { shellState });
  await screen.findByText('1:1');
  vi.useFakeTimers();
  shell.set(offline);
  await act(async () => {
    await expect(shell.active().connection.client.daemon.status({})).rejects.toMatchObject({ code: 'IPC_TIMEOUT' });
  });
  expect(screen.getByRole('alert')).toHaveTextContent('工作电脑');
  expect(shellState).toHaveBeenCalledTimes(2);
  if (mode === 'manual') fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
  await act(async () => { await vi.advanceTimersByTimeAsync(mode === 'automatic' ? 3_500 : 1_000); });
  expect(shell.connectHost).not.toHaveBeenCalled();
  await act(async () => { release(); });
  expect(screen.getByText('2:2')).toBeInTheDocument();
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
  expect(shell.connectHost).toHaveBeenCalledExactlyOnceWith(host.targetHost);
  expect(shell.posted).toEqual([]);
});

it('never revives a stale bridge after reconnect reports lost pairing', async () => {
  const shell = launch();
  await screen.findByText('1:1');
  await shell.lose();
  shell.set(connected('1:1'));
  shell.connectHost.mockRejectedValueOnce({ ...offline.error, code: 'PAIRING_REQUIRED' });
  await act(async () => { wake(); });
  expect(screen.queryByText('1:1')).toBeNull();
  await act(async () => { wake(); });
  expect(shell.connectHost).toHaveBeenCalledTimes(1);
  expect(shell.posted).toEqual([]);
});

it('does not resurrect an offline generation when the native snapshot lags', async () => {
  const shell = launch();
  await screen.findByText('1:1');
  shell.invoke.mockRejectedValueOnce(offline.error);
  await act(async () => {
    await expect(shell.active().connection.client.daemon.status({})).rejects.toMatchObject({ code: 'IPC_TIMEOUT' });
  });
  expect(screen.queryByText('1:1')).toBeNull();
  expect(screen.getByRole('alert')).toHaveTextContent('工作电脑');
});

it.each(['two', 'manual', 'legacy'])('does not wake a %s selection automatically', async reason => {
  const shell = launch(reason === 'legacy' ? { ...connected(), bindingScope: undefined } : connected());
  await screen.findByText('1:1');
  if (reason === 'manual') {
    await waitFor(() => expect(shell.active().capabilities.hostLink?.getSnapshot()).toBeTruthy());
    await act(async () => shell.active().capabilities.hostLink!.disconnect());
    expect(screen.getByText('配对并连接目标电脑')).toBeInTheDocument();
  } else await shell.lose(reason === 'two' ? { ...offline, hosts: [...offline.hosts, other] } : offline);
  vi.useFakeTimers();
  await act(async () => { wake(); await vi.advanceTimersByTimeAsync(60_000); });
  expect(shell.connectHost).not.toHaveBeenCalled();
});
