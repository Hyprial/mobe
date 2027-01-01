/**
 * #1487: the connected phone has no top connection bar. The computer it is connected to, switching, adding and
 * disconnecting live in the device entry (the rightmost footer button), which stays reachable even when the PC
 * serves no callable device read. With `targets` in the mobile catalog the phone names agents as the desktop does:
 * the recent row and the chat header carry the target's display name, not its address.
 */

import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { App } from '../../src/App';
import {
  MobileShellRoot,
  type MobilePublicDescriptor,
  type MobileShellBridge,
  type MobileShellState,
} from '../../src/app/backend';

const HOST_A = 'h.aaaaaaaaaaaaaaaaaaaaaaaaaa';
const HOST_B = 'h.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const WORKER = 'agent:alice:node:worker';

type Method = { name: string; callable: boolean; state: string; mutates: boolean };

const READS: readonly Method[] = [
  { name: 'conversations.history', callable: true, state: 'available', mutates: false },
  { name: 'conversations.list', callable: true, state: 'available', mutates: false },
  { name: 'daemon.status', callable: true, state: 'available', mutates: false },
  { name: 'targets', callable: true, state: 'available', mutates: false },
];

function descriptor(methods: readonly Method[]): MobilePublicDescriptor {
  return {
    interfaceVersion: 1, driver: 'daemon', phase: 'ready', generation: '1:1',
    catalogDigest: `sha256:${'a'.repeat(64)}`, ownerScope: 'user:alice', daemonVersion: '0.5.5.4',
    methods, verifiedWrites: [],
  };
}

const HOSTS = [
  { targetHost: HOST_A, label: 'MacBook', port: 7448, active: true, paired: true },
  { targetHost: HOST_B, label: 'Office PC', port: 7448, active: false, paired: true },
];

let extraPeers: readonly string[] = [];

function head(peer: string, index: number) {
  return { conversationId: `c.${String(index).repeat(26)}`, legacyConversationId: `dc.${index}`, kind: 'agent', peer,
    lastMessageAtMs: 1790000000000 - index, lastMessageId: `m-${index}`, messageClass: 'interaction', messages: 1 };
}

function answer(method: string, params?: { kind?: string }): unknown {
  if (method === 'targets' && params?.kind !== 'agent') {
    throw { code: 'INVALID_ARGUMENT', message: 'params do not match mobile schema', dispatch: 'not-dispatched' };
  }
  if (method === 'daemon.status') return { running: true, phase: 'serving', version: '0.5.5.4' };
  if (method === 'targets') {
    return { targets: [{ targetKind: 'agent', targetUri: WORKER, actor: WORKER, status: 'online', deliverable: true,
      agentId: `a.${'w'.repeat(26)}`, displayName: 'worker-name' }] };
  }
  if (method === 'conversations.list') {
    return { ok: true, participant: 'user:alice', nextCursor: null, recordAvailable: true, conversations: [{
      conversationId: `c.${'d'.repeat(26)}`, legacyConversationId: 'dc.one', kind: 'agent', peer: WORKER,
      lastMessageAtMs: 1790000060000, lastMessageId: 'm-1', messageClass: 'interaction', messages: 1,
    }, ...extraPeers.map((peer, index) => head(peer, index + 2))] };
  }
  if (method === 'conversations.history') {
    return { ok: true, conversationId: `c.${'d'.repeat(26)}`, entries: [], nextCursor: null, recordAvailable: true };
  }
  throw { code: 'METHOD_NOT_FOUND', message: method, dispatch: 'not-dispatched' };
}

function connected(targetHost: string, methods: readonly Method[]): MobileShellState {
  return {
    status: 'connected', targetHost, descriptor: descriptor(methods),
    hosts: HOSTS.map(h => ({ ...h, active: h.targetHost === targetHost })),
  };
}

function mount(methods: readonly Method[], switchReady?: Promise<void>) {
  let current = connected(HOST_A, methods);
  const spies = {
    switchHost: vi.fn(async (targetHost: string) => {
      if (switchReady) await switchReady;
      current = connected(targetHost, methods);
      return current;
    }),
    disconnectHost: vi.fn(async () => (current = { status: 'unpaired', hosts: HOSTS })),
  };
  const bridge: MobileShellBridge = {
    shellState: async () => current,
    importIntro: async () => current,
    startPairing: async () => current,
    pollPairing: async () => current,
    connectHost: async () => current,
    switchHost: spies.switchHost,
    disconnectHost: spies.disconnectHost,
    invoke: (async (_h: string, _g: string, method: string, params: { kind?: string }) => answer(method, params)) as MobileShellBridge['invoke'],
  };
  render(
    <MobileShellRoot
      bridge={bridge}
      pollIntervalMs={60000}
      renderConnected={({ hostKey, connection, capabilities, initialPage, onPageChange }) => (
        <App key={hostKey} backend={{ status: 'connected', connection }} capabilities={capabilities}
          initialPage={initialPage} onPageChange={onPageChange} />
      )}
    />,
  );
  return spies;
}

async function openDeviceEntry() {
  fireEvent.click(await screen.findByRole('button', { name: /^设备/ }));
  return screen.findByRole('region', { name: '电脑' });
}

async function expectOfficeConnected(section: HTMLElement) {
  const computer = within(section);
  expect(await computer.findByRole('button', { name: '切换到 MacBook' })).toBeInTheDocument();
  expect(computer.getByText('Office PC').closest('li')).toHaveTextContent('已连接');
}

describe('mobile device entry (#1487)', () => {
  afterEach(() => { cleanup(); extraPeers = []; });

  it('drops the top connection bar and names the recent agent by its display name', async () => {
    mount(READS);
    const row = await screen.findByText('worker-name');
    expect(screen.queryByRole('region', { name: '目标电脑切换栏' })).toBeNull();
    expect(screen.queryByText(HOST_A)).toBeNull();
    expect(screen.queryByText(WORKER)).toBeNull();
    fireEvent.click(row);
    await waitFor(() => expect(screen.getAllByText('worker-name').length).toBeGreaterThan(1));
    expect(screen.queryByText(WORKER)).toBeNull();
  });

  it('moves connection status, switching, adding and disconnecting into the device entry', async () => {
    const spies = mount(READS);
    const section = await openDeviceEntry();
    expect(within(section).getByText('MacBook')).toBeInTheDocument();
    expect(within(section).getByText('已连接')).toBeInTheDocument();
    fireEvent.click(within(section).getByRole('button', { name: '切换到 Office PC' }));
    await waitFor(() => expect(spies.switchHost).toHaveBeenCalledWith(HOST_B));

    const again = await openDeviceEntry();
    await expectOfficeConnected(again);
    fireEvent.click(within(again).getByRole('button', { name: '添加电脑' }));
    expect(await screen.findByText('配对并连接目标电脑')).toBeInTheDocument();
    expect(screen.getByText(/在电脑上点左下角的设备图标，选「连接手机」，再点「配对手机」/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '返回当前会话' }));

    const last = await openDeviceEntry();
    fireEvent.click(within(last).getByRole('button', { name: '断开连接' }));
    await waitFor(() => expect(spies.disconnectHost).toHaveBeenCalledTimes(1));
  });

  it('keeps the device entry when the PC serves no callable device read', async () => {
    const spies = mount(READS.map(method => ({ ...method, callable: false, state: 'not-ready' })));
    const section = await openDeviceEntry();
    expect(within(section).getByText('MacBook')).toBeInTheDocument();
    expect(screen.queryByRole('list', { name: '设备列表' })).toBeNull();
    fireEvent.click(within(section).getByRole('button', { name: '断开连接' }));
    await waitFor(() => expect(spies.disconnectHost).toHaveBeenCalledTimes(1));
  });

  it('keeps a person and an unlisted agent in recents on the phone', async () => {
    const person = `user:u.ou_${'b'.repeat(32)}`;
    extraPeers = [person, 'agent:alice:node:gone'];
    mount(READS);
    await screen.findByText('worker-name');
    const recents = screen.getByRole('navigation', { name: '最近对话' });
    await waitFor(() => expect(within(recents).getAllByRole('button')).toHaveLength(3));
    expect(recents).toHaveTextContent('联系人');
    expect(recents).toHaveTextContent('未知 Agent');
    expect(recents.textContent).not.toMatch(/agent:|user:/);

    fireEvent.click(within(recents).getByRole('button', { name: /^联系人/ }));
    expect(await screen.findByText('不能从手机给联系人发消息，只能查看。')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
  });

  it('shows one notice on the home screen while a switch is in flight', async () => {
    let finish!: () => void;
    const switchReady = new Promise<void>(resolve => { finish = resolve; });
    mount(READS, switchReady);
    const section = await openDeviceEntry();
    fireEvent.click(within(section).getByRole('button', { name: '切换到 Office PC' }));
    expect(await screen.findByRole('status', { name: '电脑连接' })).toHaveTextContent('正在切换到 Office PC');
    finish();
    await waitFor(() => expect(screen.queryByRole('status', { name: '电脑连接' })).toBeNull());
    await expectOfficeConnected(await openDeviceEntry());
  });
});
