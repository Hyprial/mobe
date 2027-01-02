/**
 * Unit tests for `MobileShellRoot`, `createMobileCapabilities`, and `getMobileShellBridge`.
 *
 * Verifies the unpaired pairing journey, connected `<App />` mounting with
 * the account of the handshake, host switching retiring the prior
 * `ManagedBackendConnection`, major protocol version mismatch upgrade hints,
 * non-blocking write revision skew banner, and revocation cleanup.
 */

import { useLayoutEffect, type ReactNode } from 'react';
import { describe, expect, it, vi, afterEach } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { App } from '../../src/App';
import { contractExamples } from '../../src/dev/contract-mock';
import type { TabDrafts } from '../../src/features/chat-channels';
import type { MobileConnectedRenderProps } from '../../src/app/backend';
import {
  MobileShellRoot,
  createMobileCapabilities,
  getMobileShellBridge,
  type ManagedBackendConnection,
  type MobilePublicDescriptor,
  type MobileCapabilitiesProjection,
  type MobileShellBridge,
  type MobileShellState,
} from '../../src/app/backend';
import * as connections from '../../src/app/backend/connection';
import { createBackendConnection, superviseStream } from '../../src/app/backend/connection';
import { createMobileTransport, normalizeMobileMethods } from '../../src/app/backend/mobile-shell';
import type { QrCamera } from '../../src/components/qr';
import { createConnectedGuiCapabilities } from '../../src/app/capabilities';
import { SubscriptionDecoder, type SubscriptionNotice } from '../../src/client/subscription';

const MOBILE_METHODS = [
  { name: 'conversations.history', callable: true, state: 'available', mutates: false },
  { name: 'conversations.list', callable: true, state: 'available', mutates: false },
  { name: 'conversations.post', callable: true, state: 'available', mutates: true },
  { name: 'daemon.status', callable: true, state: 'available', mutates: false },
  { name: 'message.send', callable: true, state: 'available', mutates: true },
  { name: 'message.send.key_lookup', callable: true, state: 'available', mutates: false },
] as const;

function makeDescriptor(generation: string, ownerScope = 'u:owner-1'): MobilePublicDescriptor {
  return {
    interfaceVersion: 1,
    driver: 'daemon',
    phase: 'ready',
    generation,
    catalogDigest: `sha256:${'a'.repeat(64)}`,
    ownerScope,
    daemonVersion: '0.5.5.4',
    methods: MOBILE_METHODS,
    verifiedWrites: ['conversations.post', 'message.send'],
  };
}

function makeBridge(initial: MobileShellState): {
  bridge: MobileShellBridge;
  setState: (next: MobileShellState) => void;
  spies: {
    shellState: ReturnType<typeof vi.fn>;
    importIntro: ReturnType<typeof vi.fn>;
    startPairing: ReturnType<typeof vi.fn>;
    pollPairing: ReturnType<typeof vi.fn>;
    connectHost: ReturnType<typeof vi.fn>;
    switchHost: ReturnType<typeof vi.fn>;
    disconnectHost: ReturnType<typeof vi.fn>;
    invoke: ReturnType<typeof vi.fn>;
  };
} {
  let current = initial;
  const spies = {
    shellState: vi.fn(async () => current),
    importIntro: vi.fn(async () => current),
    startPairing: vi.fn(async () => current),
    pollPairing: vi.fn(async () => current),
    connectHost: vi.fn(async () => current),
    switchHost: vi.fn(async () => current),
    disconnectHost: vi.fn(async () => current),
    invoke: vi.fn(async () => ({})),
  };
  const bridge: MobileShellBridge = {
    shellState: spies.shellState,
    importIntro: spies.importIntro,
    startPairing: spies.startPairing,
    pollPairing: spies.pollPairing,
    connectHost: spies.connectHost,
    switchHost: spies.switchHost,
    disconnectHost: spies.disconnectHost,
    invoke: spies.invoke as MobileShellBridge['invoke'],
  };
  return {
    bridge,
    setState(next) {
      current = next;
    },
    spies,
  };
}

afterEach(() => {
  delete (globalThis as { __MOBE_MOBILE_BRIDGE__?: unknown }).__MOBE_MOBILE_BRIDGE__;
});

describe('mobile-shell composition root', () => {
  it('returns undefined when no mobile bridge global is injected', () => {
    expect(getMobileShellBridge()).toBeUndefined();
  });

  it('completes unpaired intro import and short-code pairing into connected App without login gate', async () => {
    const hostA = 'h.g6emb5da7ocvmy7ms74nhhexwz';
    const { bridge, setState, spies } = makeBridge({
      status: 'unpaired',
      hosts: [],
    });

    spies.importIntro.mockImplementationOnce(async () => {
      const next: MobileShellState = {
        status: 'unpaired',
        hosts: [{ targetHost: hostA, label: 'Office PC', port: 7448, active: false, paired: false }],
      };
      setState(next);
      return next;
    });
    spies.startPairing.mockImplementationOnce(async () => {
      const next: MobileShellState = {
        status: 'pairing_pending',
        targetHost: hostA,
        installationName: 'My Phone',
        expiresAtMs: Date.now() + 60_000,
        daemonVersion: '0.5.5.4',
        hosts: [{ targetHost: hostA, label: 'Office PC', port: 7448, active: false, paired: false }],
      };
      setState(next);
      return next;
    });
    spies.pollPairing.mockImplementationOnce(async () => {
      const next: MobileShellState = {
        status: 'connected',
        targetHost: hostA,
        hosts: [{ targetHost: hostA, label: 'Office PC', port: 7448, active: true, paired: true }],
        descriptor: makeDescriptor('1:2', 'u:verified-owner'),
      };
      setState(next);
      return next;
    });
    spies.invoke.mockImplementation(async (_host: string, _gen: string, method: string) => {
      if (method === 'conversations.list') return { conversations: [], hasMore: false };
      if (method === 'daemon.status') return { running: true, phase: 'ready', version: '0.5.5.4' };
      return {};
    });

    render(
      <MobileShellRoot
        bridge={bridge}
        pollIntervalMs={60000}
        renderConnected={({ hostKey, connection, capabilities, initialPage, onPageChange }) => (
          <App
            key={hostKey}
            backend={{ status: 'connected', connection }}
            capabilities={capabilities}
            initialPage={initialPage}
            onPageChange={onPageChange}
          />
        )}
      />,
    );

    await screen.findByText('配对并连接目标电脑');

    fireEvent.change(screen.getByLabelText('引介码 JSON'), {
      target: { value: '{"v":1,"kind":"mobe-mobile-intro"}' },
    });
    fireEvent.change(screen.getByLabelText('电脑备注名（可选）'), {
      target: { value: 'Office PC' },
    });
    fireEvent.click(screen.getByRole('button', { name: '导入引介码' }));

    await waitFor(() => expect(spies.importIntro).toHaveBeenCalledTimes(1));

    fireEvent.change(screen.getByLabelText('8 位配对短码或配对码 JSON'), {
      target: { value: '4821 3057' },
    });
    fireEvent.click(screen.getByRole('button', { name: '发起配对' }));

    await screen.findByText('等待目标电脑确认');
    fireEvent.click(screen.getByRole('button', { name: '立即检查状态' }));

    await screen.findByRole('navigation', { name: '侧栏' });
    expect(screen.queryByRole('region', { name: '目标电脑切换栏' })).toBeNull();
    expect(screen.queryByText('请先登录')).toBeNull();
  });

  it.each([['alice', 'alice'], [undefined, '我'], ['  ', '我']])('names the account from ownerName %j as %s, never by its id', async (ownerName, shown) => {
    const owner = 'u.00000000-0000-4000-8000-000000000001';
    const caps = createMobileCapabilities({ ownerScope: owner, ...(ownerName === undefined ? {} : { ownerName }) });
    expect(caps).toEqual({ pairedAccount: { owner, name: ownerName }, hostLink: undefined });
    const hosts = [{ targetHost: 'h.aaaaaaaaaaaaaaaaaaaaaaaaaa', label: 'PC', port: 7448, active: true, paired: true }];
    const { bridge } = makeBridge({ status: 'connected', targetHost: hosts[0].targetHost, hosts,
      descriptor: { ...makeDescriptor('1:1', owner), ...(ownerName === undefined ? {} : { ownerName }) } });
    render(<MobileShellRoot bridge={bridge} renderConnected={({ hostKey, connection, capabilities }) => (
      <App key={hostKey} backend={{ status: 'connected', connection }} capabilities={capabilities} />
    )} />);
    fireEvent.click(await screen.findByRole('button', { name: '我的账号' }));
    expect((await screen.findAllByText(shown)).length).toBeGreaterThan(0);
    expect(document.body.innerHTML).not.toContain('00000000-0000-4000');
  });

  it('retires previous ManagedBackendConnection when switching hosts and displays skew notice', async () => {
    const hostA = 'h.aaaaaaaaaaaaaaaaaaaaaaaaaa';
    const hostB = 'h.bbbbbbbbbbbbbbbbbbbbbbbbbb';
    const hostsA = [
      { targetHost: hostA, label: 'Host A', port: 7448, active: true, paired: true },
      { targetHost: hostB, label: 'Host B', port: 7448, active: false, paired: true },
    ];
    const hostsB = [
      { targetHost: hostA, label: 'Host A', port: 7448, active: false, paired: true },
      { targetHost: hostB, label: 'Host B', port: 7448, active: true, paired: true },
    ];
    const { bridge, setState, spies } = makeBridge({
      status: 'connected',
      targetHost: hostA,
      hosts: hostsA,
      descriptor: makeDescriptor('1:1', 'u:owner-a'),
      skewNotice: {
        kind: 'method-incompatible',
        disabledMethods: ['message.send'],
        message: '当前与目标电脑存在版本差异，已停用不相容操作（message.send）。',
      },
    });
    spies.switchHost.mockImplementationOnce(async () => {
      const next: MobileShellState = {
        status: 'connected',
        targetHost: hostB,
        hosts: hostsB,
        descriptor: makeDescriptor('2:4', 'u:owner-b'),
      };
      setState(next);
      return next;
    });

    const connections: ManagedBackendConnection[] = [];
    const hostLinks = new Set<unknown>();
    let hostLink: MobileCapabilitiesProjection['hostLink'];
    render(
      <MobileShellRoot
        bridge={bridge}
        renderConnected={({ hostKey, connection, capabilities }) => {
          if (!connections.includes(connection)) connections.push(connection);
          hostLink = capabilities.hostLink;
          hostLinks.add(capabilities.hostLink);
          return <div data-testid="mounted-app">{hostKey}</div>;
        }}
      />,
    );

    await screen.findByText(`${hostA}:1:1`);
    expect(screen.getByRole('status')).toHaveTextContent('message.send');
    expect(connections).toHaveLength(1);
    const firstConnection = connections[0];

    await waitFor(() => expect(hostLink?.getSnapshot()).toEqual({
      current: { targetHost: hostA, label: 'Host A' },
      others: [{ targetHost: hostB, label: 'Host B' }],
      busy: false,
    }));
    act(() => hostLink!.switchTo(hostB));

    await screen.findByText(`${hostB}:2:4`);
    expect(spies.switchHost).toHaveBeenCalledWith(hostB);
    expect(hostLinks.size).toBe(1);
    await waitFor(() => expect(hostLink?.getSnapshot()?.current).toEqual({ targetHost: hostB, label: 'Host B' }));
    expect(connections).toHaveLength(2);

    await expect(firstConnection.client.daemon.status({})).rejects.toMatchObject({
      code: 'BACKEND_CONNECTION_RETIRED',
      dispatch: 'not-dispatched',
    });
    expect(spies.invoke).not.toHaveBeenCalled();
  });

  it('shows both protocol versions and upgrade side on major version mismatch', async () => {
    const { bridge } = makeBridge({
      status: 'disconnected',
      targetHost: 'h.aaaaaaaaaaaaaaaaaaaaaaaaaa',
      hosts: [],
      error: {
        code: 'VERSION_MISMATCH',
        dispatch: 'not-dispatched',
        message: '协议主版本不兼容',
      },
      versionMismatch: {
        clientVersion: 1,
        daemonVersion: 2,
        upgradeSide: 'mobile',
      },
    });

    render(
      <MobileShellRoot
        bridge={bridge}
        renderConnected={() => <div>unexpected</div>}
      />,
    );

    await screen.findByText('协议主版本不兼容');
    expect(screen.getByText('手机端协议版本：v1')).toBeInTheDocument();
    expect(screen.getByText('目标电脑 daemon 协议版本：v2')).toBeInTheDocument();
    expect(screen.getByText('请升级手机应用后再重新连接。')).toBeInTheDocument();
  });

  it('clears connected view and retires connection when revocation arrives during invoke', async () => {
    const hostA = 'h.aaaaaaaaaaaaaaaaaaaaaaaaaa';
    const { bridge, setState, spies } = makeBridge({
      status: 'connected',
      targetHost: hostA,
      hosts: [{ targetHost: hostA, label: 'Host A', port: 7448, active: true, paired: true }],
      descriptor: makeDescriptor('1:1', 'u:owner-a'),
    });

    spies.invoke.mockImplementationOnce(async () => {
      setState({
        status: 'unpaired',
        hosts: [{ targetHost: hostA, label: 'Host A', port: 7448, active: false, paired: false }],
        notice: '目标电脑已撤销当前设备的访问授权，请重新配对。',
      });
      throw {
        code: 'CALLER_NOT_AUTHORIZED',
        dispatch: 'not-dispatched',
        message: 'binding revoked',
        revoked: true,
      };
    });

    let activeConn: ManagedBackendConnection | null = null;
    render(
      <MobileShellRoot
        bridge={bridge}
        renderConnected={({ connection }) => {
          activeConn = connection;
          return <div data-testid="connected-view">ready</div>;
        }}
      />,
    );

    await screen.findByTestId('connected-view');
    expect(activeConn).not.toBeNull();

    await act(async () => {
      await expect(activeConn!.client.daemon.status({})).rejects.toMatchObject({
        code: 'CALLER_NOT_AUTHORIZED',
      });
    });

    await screen.findByText('目标电脑已撤销当前设备的访问授权，请重新配对。');
    expect(screen.queryByTestId('connected-view')).toBeNull();
  });

  it('refreshes into disconnected view on unknown write timeout and reconnects to a new generation', async () => {
    const hostA = 'h.cccccccccccccccccccccccccc';
    const hostList = [{ targetHost: hostA, label: 'Desk PC', port: 7448, active: true, paired: true }];
    const { bridge, setState, spies } = makeBridge({
      status: 'connected',
      targetHost: hostA,
      hosts: hostList,
      descriptor: makeDescriptor('1:1', 'u:owner-a'),
    });

    spies.invoke.mockImplementationOnce(async () => {
      setState({
        status: 'disconnected',
        targetHost: hostA,
        hosts: [{ targetHost: hostA, label: 'Desk PC', port: 7448, active: false, paired: true }],
        error: {
          code: 'IPC_TIMEOUT',
          dispatch: 'unknown',
          message: 'stream closed while awaiting write response',
        },
      });
      throw {
        code: 'IPC_TIMEOUT',
        dispatch: 'unknown',
        message: 'stream closed while awaiting write response',
      };
    });

    spies.connectHost.mockImplementationOnce(async () => {
      const next: MobileShellState = {
        status: 'connected',
        targetHost: hostA,
        hosts: hostList,
        descriptor: makeDescriptor('3:2', 'u:owner-a'),
        lastReconcile: {
          settledCount: 1,
          stillUnknownCount: 0,
          skippedUnsupportedCount: 0,
        },
      };
      setState(next);
      return next;
    });

    const connections: ManagedBackendConnection[] = [];
    render(
      <MobileShellRoot
        bridge={bridge}
        renderConnected={({ hostKey, connection }) => {
          if (!connections.includes(connection)) connections.push(connection);
          return <div data-testid="connected-host-key">{hostKey}</div>;
        }}
      />,
    );

    await screen.findByText(`${hostA}:1:1`);
    const firstConnection = connections[0];

    await act(async () => {
      await expect(
        firstConnection.client.message.send({
          to: ['agent://a1'],
          conversationId: 'c.1',
          message: 'hello',
          summary: 'hello',
          idempotencyKey: 'op-key-timeout-1',
        }),
      ).rejects.toMatchObject({
        code: 'IPC_TIMEOUT',
        dispatch: 'unknown',
      });
    });

    await screen.findByText('尚未连接到目标电脑');
    expect(screen.queryByTestId('connected-host-key')).toBeNull();
    await expect(firstConnection.client.daemon.status({})).rejects.toMatchObject({
      code: 'BACKEND_CONNECTION_RETIRED',
    });

    fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
    await screen.findByText(`${hostA}:3:2`);
    expect(spies.connectHost).toHaveBeenCalledWith(hostA);
    expect(connections).toHaveLength(2);
    expect(spies.invoke).toHaveBeenCalledTimes(1);
    await expect(firstConnection.client.message.send({
      to: ['agent://a1'],
      conversationId: 'c.1',
      message: 'stale draft',
      summary: 'stale draft',
      idempotencyKey: 'op-key-stale-1',
    })).rejects.toMatchObject({ code: 'BACKEND_CONNECTION_RETIRED' });
    expect(spies.invoke).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['HOST_BRIDGE_TRANSPORT_ERROR', 'not-dispatched', true],
    ['HOST_BRIDGE_TRANSPORT_ERROR', 'dispatched', false],
    ['INVALID_ARGUMENT', 'not-dispatched', false],
    ['UNRECOGNIZED_BRIDGE_FIXTURE_ERROR', 'not-dispatched', false],
  ] as const)('handles %s with dispatch %s (retires=%s)', async (code, dispatch, retires) => {
    const targetHost = 'h.eeeeeeeeeeeeeeeeeeeeeeeeee';
    const hosts = [{ targetHost, label: 'Desk PC', port: 7448, active: true, paired: true }];
    const { bridge, setState, spies } = makeBridge({
      status: 'connected',
      targetHost,
      hosts,
      descriptor: makeDescriptor('1:1'),
    });
    const error = { code, dispatch, message: 'request failed' } as const;
    spies.invoke.mockImplementationOnce(async () => {
      if (retires) {
        setState({ status: 'disconnected', targetHost, hosts, error });
      }
      throw error;
    });

    let connection: ManagedBackendConnection | undefined;
    render(
      <MobileShellRoot
        bridge={bridge}
        renderConnected={(connected) => {
          connection = connected.connection;
          return <div data-testid="transport-connected">ready</div>;
        }}
      />,
    );
    await screen.findByTestId('transport-connected');
    const original = connection!;
    spies.shellState.mockClear();

    await act(async () => {
      await expect(original.client.daemon.status({})).rejects.toMatchObject(error);
    });
    expect(spies.invoke).toHaveBeenCalledTimes(1);
    expect(spies.connectHost).not.toHaveBeenCalled();

    if (retires) {
      await screen.findByText('尚未连接到目标电脑');
      expect(spies.shellState).toHaveBeenCalledTimes(1);
      expect(screen.queryByTestId('transport-connected')).toBeNull();
      await expect(original.client.daemon.status({})).rejects.toMatchObject({
        code: 'BACKEND_CONNECTION_RETIRED',
        dispatch: 'not-dispatched',
      });
      expect(spies.invoke).toHaveBeenCalledTimes(1);
    } else {
      expect(spies.shellState).not.toHaveBeenCalled();
      expect(screen.getByTestId('transport-connected')).toBeInTheDocument();
      await expect(original.client.daemon.status({})).resolves.toBeDefined();
      expect(spies.invoke).toHaveBeenCalledTimes(2);
    }
  });

  it('refreshes into disconnected view when invoke receives BACKEND_CONNECTION_RETIRED', async () => {
    const hostA = 'h.dddddddddddddddddddddddddd';
    const { bridge, setState, spies } = makeBridge({
      status: 'connected',
      targetHost: hostA,
      hosts: [{ targetHost: hostA, label: 'Lab PC', port: 7448, active: true, paired: true }],
      descriptor: makeDescriptor('1:1', 'u:owner-a'),
    });

    spies.invoke.mockImplementationOnce(async () => {
      setState({
        status: 'disconnected',
        targetHost: hostA,
        hosts: [{ targetHost: hostA, label: 'Lab PC', port: 7448, active: false, paired: true }],
        error: {
          code: 'BACKEND_CONNECTION_RETIRED',
          dispatch: 'not-dispatched',
          message: 'active session descriptor missing',
        },
      });
      throw {
        code: 'BACKEND_CONNECTION_RETIRED',
        dispatch: 'not-dispatched',
        message: 'active session descriptor missing',
      };
    });

    let activeConn: ManagedBackendConnection | null = null;
    render(
      <MobileShellRoot
        bridge={bridge}
        renderConnected={({ connection }) => {
          activeConn = connection;
          return <div data-testid="connected-lab">ready</div>;
        }}
      />,
    );

    await screen.findByTestId('connected-lab');
    await act(async () => {
      await expect(activeConn!.client.daemon.status({})).rejects.toMatchObject({
        code: 'BACKEND_CONNECTION_RETIRED',
      });
    });

    await screen.findByText('尚未连接到目标电脑');
    expect(screen.getByRole('button', { name: '重新连接' })).toBeInTheDocument();
  });

  it('streams SSE chunks through mobile transport, cancels on abort, and refuses legacy or revoked sessions', async () => {
    const hostA = 'h.eeeeeeeeeeeeeeeeeeeeeeeeee';
    const baseDescriptor = makeDescriptor('2:5', 'u:owner-stream');
    const streamDescriptor: MobilePublicDescriptor = {
      ...baseDescriptor,
      capabilities: ['server-stream'],
      methods: [
        ...baseDescriptor.methods,
        {
          name: 'daemon.subscribe',
          callable: true,
          state: 'available',
          mutates: false,
          mode: 'server-stream',
        },
      ],
    };
    const encoder = new TextEncoder();
    const chunks: (Uint8Array | null)[] = [
      encoder.encode('event: reset\ndata: {"type":"reset","seq":1,"epoch":"e1","phase":"serving","reason":"open"}\n\n'),
      encoder.encode(': ping\n\nevent: history\ndata: {"type":"history","seq":2,"epoch":"e1","phase":"serving","conversationId":"c.aaaaaaaaaaaaaaaaaaaaaaaaaa","version":"v2"}\n\n'),
      null,
    ];
    const streamOpen = vi.fn(async () => 'ms_1');
    const streamRead = vi.fn(async () => chunks.shift() ?? null);
    const streamClose = vi.fn(async () => {});
    const onRetire = vi.fn();
    const onRefreshState = vi.fn();
    const { bridge } = makeBridge({
      status: 'connected',
      targetHost: hostA,
      hosts: [{ targetHost: hostA, label: 'Stream PC', port: 7449, active: true, paired: true }],
      descriptor: streamDescriptor,
    });
    const streamBridge: MobileShellBridge = {
      ...bridge,
      streamOpen,
      streamRead,
      streamClose,
    };

    const transport = createMobileTransport({
      bridge: streamBridge,
      targetHost: hostA,
      descriptor: streamDescriptor,
      onRetire,
      onRefreshState,
      isMethodAvailable: (method) => method === 'daemon.subscribe',
    });

    const decoder = new SubscriptionDecoder('c.aaaaaaaaaaaaaaaaaaaaaaaaaa');
    const notices: SubscriptionNotice[] = [];
    const controller = new AbortController();
    const outcome = await transport.stream(
      'daemon.subscribe',
      { conversationId: 'c.aaaaaaaaaaaaaaaaaaaaaaaaaa' },
      controller.signal,
      (bytes) => {
        for (const notice of decoder.push(bytes)) {
          if (notice) notices.push(notice);
        }
      },
    );
    expect(outcome).toBe('disconnected');
    expect(streamOpen).toHaveBeenCalledWith(hostA, '2:5', 'daemon.subscribe', {
      conversationId: 'c.aaaaaaaaaaaaaaaaaaaaaaaaaa',
    });
    expect(streamClose).toHaveBeenCalledWith('ms_1');
    expect(notices).toEqual([
      { type: 'reset', seq: 1, epoch: 'e1', phase: 'serving', reason: 'open' },
      {
        type: 'history',
        seq: 2,
        epoch: 'e1',
        phase: 'serving',
        conversationId: 'c.aaaaaaaaaaaaaaaaaaaaaaaaaa',
        version: 'v2',
      },
    ]);

    const legacyTransport = createMobileTransport({
      bridge: streamBridge,
      targetHost: hostA,
      descriptor: { ...baseDescriptor, capabilities: [] },
      onRetire,
      onRefreshState,
      isMethodAvailable: () => true,
    });
    expect(
      await legacyTransport.stream('daemon.subscribe', {}, new AbortController().signal, () => {}),
    ).toBe('refused');

    streamOpen.mockRejectedValueOnce({
      code: 'CALLER_NOT_AUTHORIZED',
      dispatch: 'not-dispatched',
      message: 'binding revoked',
      revoked: true,
    });
    expect(
      await transport.stream('daemon.subscribe', {}, new AbortController().signal, () => {}),
    ).toBe('refused');
    expect(onRetire).toHaveBeenCalledTimes(1);
    expect(onRefreshState).toHaveBeenCalledTimes(1);
  });

  it.each([[['conversations.create'], true], [[], false]])('with %j served, asks the computer for group list notices: %s', async (served, asks) => {
    const targetHost = 'h.gggggggggggggggggggggggggg';
    const base = makeDescriptor('4:1');
    const extra = ['daemon.subscribe', 'conversations.get', ...served];
    const { bridge } = makeBridge({
      status: 'connected', targetHost, hosts: [{ targetHost, label: 'PC', port: 7448, active: true, paired: true }],
      descriptor: { ...base, capabilities: ['server-stream'], verifiedWrites: [...base.verifiedWrites, ...served], methods: [...base.methods, ...extra.map(name => ({
        name, callable: true, state: 'available', mutates: name === 'conversations.create',
        ...(name === 'daemon.subscribe' ? { mode: 'server-stream' as const } : {}),
      }))] },
    });
    const opened: object[] = [];
    let send: (chunk: Uint8Array) => void = () => {};
    const streaming: MobileShellBridge = { ...bridge,
      streamOpen: async (_host, _generation, _method, params) => { opened.push(params); return `ms_${opened.length}`; },
      streamRead: () => new Promise(resolve => { send = resolve; }),
      streamClose: async () => {} };
    let watch: ReturnType<typeof createConnectedGuiCapabilities>['watchGroupList'];
    const view = render(<MobileShellRoot bridge={streaming} renderConnected={({ connection }) => {
      watch ??= createConnectedGuiCapabilities(connection).watchGroupList;
      return <div>ready</div>;
    }} />);
    await screen.findByText('ready');
    await waitFor(() => expect(opened).toHaveLength(1));
    expect(watch !== undefined).toBe(asks);
    if (watch) {
      const notified = vi.fn();
      const stop = watch(notified);
      await waitFor(() => expect(opened.at(-1)).toHaveProperty('groups', true));
      const frame = { type: 'reset', reason: 'open', seq: 1, epoch: 'e1', phase: 'serving' };
      await waitFor(() => {
        send(new TextEncoder().encode(`event: reset\ndata: ${JSON.stringify(frame)}\n\n`));
        expect(notified).toHaveBeenCalled();
      });
      stop();
    }
    expect(opened.some(params => 'groups' in params)).toBe(asks);
    view.unmount();
  });

  it('preserves mode server-stream only for negotiated stream methods and closes prior/suspended opens', async () => {
    const hostA = 'h.ffffffffffffffffffffffffff';
    const baseDescriptor = makeDescriptor('3:1', 'u:owner-mode');
    const negotiatedState: MobileShellState = {
      status: 'connected',
      targetHost: hostA,
      hosts: [{ targetHost: hostA, label: 'Mode PC', port: 7449, active: true, paired: true }],
      descriptor: {
        ...baseDescriptor,
        capabilities: ['server-stream'],
        methods: [
          ...baseDescriptor.methods.map((m) => ({
            ...m,
            mode: m.name === 'daemon.status' ? ('server-stream' as const) : undefined,
          })),
          {
            name: 'daemon.subscribe',
            callable: true,
            state: 'available',
            mutates: false,
            mode: 'server-stream',
          },
        ],
      },
    };
    const { bridge } = makeBridge(negotiatedState);
    let capturedMethods: readonly Record<string, unknown>[] = [];
    render(
      <MobileShellRoot
        bridge={bridge}
        renderConnected={({ connection }) => {
          capturedMethods = (connection.methods ?? []) as unknown as readonly Record<string, unknown>[];
          return <div data-testid="mode-ready">ready</div>;
        }}
      />,
    );
    await screen.findByTestId('mode-ready');
    const subEntry = capturedMethods.find((entry) => entry.name === 'daemon.subscribe');
    const listEntry = capturedMethods.find((entry) => entry.name === 'conversations.list');
    expect(subEntry).toBeDefined();
    expect(listEntry && 'mode' in listEntry).toBe(false);

    const normalized = normalizeMobileMethods({
      ...baseDescriptor,
      capabilities: ['server-stream'],
      methods: [
        ...baseDescriptor.methods,
        {
          name: 'daemon.subscribe',
          callable: true,
          state: 'available',
          mutates: false,
          mode: 'server-stream',
        },
        {
          name: 'conversations.post',
          callable: true,
          state: 'available',
          mutates: true,
          mode: 'server-stream',
        },
      ],
    });
    expect(normalized.find((m) => m.name === 'daemon.subscribe')?.mode).toBe('server-stream');
    expect(normalized.find((m) => m.name === 'conversations.list')?.mode).toBeUndefined();
    expect(normalized.find((m) => m.name === 'conversations.post')?.mode).toBeUndefined();

    const unnegotiated = normalizeMobileMethods({
      ...baseDescriptor,
      capabilities: [],
      methods: [
        {
          name: 'daemon.subscribe',
          callable: true,
          state: 'available',
          mutates: false,
          mode: 'server-stream',
        },
      ],
    });
    expect(unnegotiated[0].mode).toBeUndefined();

    let resolveOpen: ((id: string) => void) | null = null;
    const streamClose = vi.fn(async () => {});
    const streamOpen = vi.fn(
      () => new Promise<string>((resolve) => {
        resolveOpen = resolve;
      }),
    );
    const streamRead = vi.fn(async () => null);
    const tracked = new Set<() => void>();
    const transport = createMobileTransport({
      bridge: { ...bridge, streamOpen, streamRead, streamClose },
      targetHost: hostA,
      descriptor: {
        ...baseDescriptor,
        capabilities: ['server-stream'],
        methods: [
          ...baseDescriptor.methods,
          {
            name: 'daemon.subscribe',
            callable: true,
            state: 'available',
            mutates: false,
            mode: 'server-stream',
          },
        ],
      },
      onRetire: vi.fn(),
      onRefreshState: vi.fn(),
      isMethodAvailable: () => true,
      closePriorStreams: () => {
        for (const close of [...tracked]) close();
        tracked.clear();
      },
      trackActiveStream: (close) => {
        tracked.add(close);
        return () => tracked.delete(close);
      },
    });
    const received: Uint8Array[] = [];
    const pending = transport.stream(
      'daemon.subscribe',
      {},
      new AbortController().signal,
      (chunk) => received.push(chunk),
    );
    for (const close of [...tracked]) close();
    tracked.clear();
    resolveOpen!('ms_late');
    expect(await pending).toBe('disconnected');
    expect(streamClose).toHaveBeenCalledWith('ms_late');
    expect(received).toHaveLength(0);
  });
});

describe('Mac remote composition', () => {
  const example = contractExamples('mobile.pair.create').find(e => e.name === 'created')!.result as unknown as {
    targetHost: string; pairingLink: string; introCode: string; pairingCode: string; expiresAtMs: number;
  };
  const host = { targetHost: example.targetHost, label: 'Lab', active: true, paired: true, port: 7448 };
  const other = `h.${'b'.repeat(26)}`;
  const empty = { status: 'unpaired', hosts: [] } as const;
  const imported = { status: 'unpaired', hosts: [{ ...host, active: false, paired: false }] } as const;
  const pending = {
    status: 'pairing_pending', targetHost: host.targetHost, installationName: 'Mac',
    expiresAtMs: example.expiresAtMs, daemonVersion: '1', hosts: imported.hosts,
  } as const;
  const offline = {
    status: 'disconnected', targetHost: host.targetHost, hosts: [{ ...host, active: false }],
    error: { code: 'IPC_TIMEOUT', dispatch: 'unknown', message: 'offline' },
  } as const;
  const revoked = { code: 'CALLER_NOT_AUTHORIZED', revoked: true, dispatch: 'not-dispatched', message: 'revoked' } as const;
  const ready = (generation = '1', owner = 'u:a', bindingScope = 'scope-a') => ({
    status: 'connected' as const, targetHost: host.targetHost, hosts: [host], bindingScope,
    descriptor: makeDescriptor(generation, owner),
  });
  const address = ['direct', 'peer', 'same-conversation'] as const;
  const mode = { macRemote: true };
  type Capture = MobileConnectedRenderProps & { chatDrafts?: { owner: string; store: TabDrafts } };
  function mount(initial: MobileShellState, streams: Pick<MobileShellBridge, 'streamOpen' | 'streamRead' | 'streamClose'> = {},
    options: { macRemote: boolean; camera?: QrCamera } = mode, child?: (props: Capture) => ReactNode) {
    const setup = makeBridge(initial);
    const bridge = { ...setup.bridge, ...streams };
    let current: Capture | undefined;
    const view = render(<MobileShellRoot {...options} bridge={bridge} pollIntervalMs={60_000}
      renderConnected={props => {
        current = props;
        return <div data-testid="remote-session">{props.hostKey}{child?.(props)}</div>;
      }} />);
    const active = () => {
      expect(current).toBeDefined();
      return current!;
    };
    const drafts = () => {
      const { chatDrafts } = active();
      expect(chatDrafts).toBeDefined();
      chatDrafts!.store.allow([{ peer: address[1], conversationId: address[2] }], []);
      return chatDrafts!.store;
    };
    return { ...setup, ...view, active, drafts };
  }
  function submit(link = example.pairingLink) {
    const input = screen.getByLabelText('配对链接') as HTMLInputElement;
    fireEvent.change(input, { target: { value: link } });
    fireEvent.submit(input.form!);
    expect(input.value).toBe('');
    return input;
  }
  function wake() { window.dispatchEvent(new Event('pageshow')); }
  afterEach(() => { vi.restoreAllMocks(); });

  it('submits the exact QR payload once, waits for approval and shows the remote target', async () => {
    vi.spyOn(Date, 'now').mockReturnValue(example.expiresAtMs - 1);
    const { spies } = mount(empty);
    spies.importIntro.mockResolvedValue(imported);
    spies.startPairing.mockResolvedValue(pending);
    spies.pollPairing.mockResolvedValue(ready());
    await screen.findByText('配对并连接目标电脑');
    expect(screen.queryByText('扫码配对')).toBeNull();
    expect(screen.queryByText('手动配对')).toBeNull();
    const url = location.href;
    const input = submit();
    fireEvent.submit(input.form!);
    await screen.findByText('等待目标电脑确认');
    expect(spies.importIntro).toHaveBeenCalledExactlyOnceWith(example.introCode, null);
    expect(spies.startPairing).toHaveBeenCalledExactlyOnceWith(host.targetHost, example.pairingCode, 'Mac');
    fireEvent.click(screen.getByText('立即检查状态'));
    await screen.findByTestId('remote-session');
    expect(screen.getByLabelText('远程电脑')).toHaveTextContent(host.targetHost);
    expect(location.href).toBe(url);
    expect(JSON.stringify([history.state, sessionStorage, localStorage])).not.toContain(example.pairingLink);
  });

  it.each(['foreign', 'expired'])('clears a %s link before calling the bridge', async kind => {
    vi.spyOn(Date, 'now').mockReturnValue(example.expiresAtMs);
    const { spies } = mount(empty);
    await screen.findByText('配对并连接目标电脑');
    submit(kind === 'expired' ? example.pairingLink : 'invalid');
    expect(screen.getByRole('alert')).toHaveTextContent(kind === 'expired' ? '过期' : '无效');
    expect(spies.importIntro).not.toHaveBeenCalled();
    expect(spies.startPairing).not.toHaveBeenCalled();
  });

  it('does not echo a rejected pairing secret or send it to another target', async () => {
    vi.spyOn(Date, 'now').mockReturnValue(example.expiresAtMs - 1);
    const { spies } = mount(imported);
    await screen.findByText('配对并连接目标电脑');
    submit(example.pairingLink.replace(host.targetHost, other));
    expect(spies.importIntro).not.toHaveBeenCalled();
    spies.importIntro.mockRejectedValueOnce(new Error(example.pairingLink));
    submit();
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('配对失败'));
    expect(document.body.innerHTML).not.toContain(example.pairingLink);
    expect(spies.startPairing).not.toHaveBeenCalled();
  });

  it('never starts pairing after a late import from an unmounted window', async () => {
    vi.spyOn(Date, 'now').mockReturnValue(example.expiresAtMs - 1);
    const { spies, unmount } = mount(empty);
    let finish!: (state: MobileShellState) => void;
    spies.importIntro.mockReturnValueOnce(new Promise<MobileShellState>(resolve => { finish = resolve; }));
    await screen.findByText('配对并连接目标电脑');
    submit();
    expect(spies.importIntro).toHaveBeenCalledTimes(1);
    unmount();
    await act(async () => { finish(imported); });
    expect(spies.startPairing).not.toHaveBeenCalled();
  });

  it.each([
    ['missing binding', { ...ready(), bindingScope: undefined }],
    ['blank binding', ready('1', 'u:a', '  ')],
    ['wrong target', { ...ready(), targetHost: other }],
    ['unpaired', { ...ready(), hosts: imported.hosts }],
    ['multiple hosts', { ...ready(), hosts: [host, { ...host, targetHost: other }] }],
  ] as const)('denies an inconsistent connected snapshot (%s)', async (_, snapshot) => {
    mount(snapshot);
    await waitFor(() => expect(screen.queryByText('正在读取移动连接状态')).toBeNull());
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(await screen.findByRole('alert')).toHaveTextContent('远程');
  });

  it('shares a single manual and timer poll and refuses a different target returned after approval', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      const { spies } = mount(pending);
      let finish!: (state: MobileShellState) => void;
      spies.pollPairing.mockReturnValue(new Promise<MobileShellState>(resolve => { finish = resolve; }));
      await act(async () => {});
      fireEvent.click(screen.getByText('立即检查状态'));
      await act(async () => { vi.advanceTimersByTime(60_000); });
      expect(spies.pollPairing).toHaveBeenCalledTimes(1);
      await act(async () => { finish({ ...ready(), targetHost: other, hosts: [{ ...host, targetHost: other }] }); });
      expect(screen.queryByTestId('remote-session')).toBeNull();
      expect(screen.getByRole('alert')).toHaveTextContent('远程');
    } finally {
      vi.useRealTimers();
    }
  });

  it('isolates two windows with identical owner, target, generation and conversation', async () => {
    const before = sessionStorage.getItem('mobe.chat.drafts.v1');
    const a = mount(ready());
    await screen.findByTestId('remote-session');
    a.drafts().save(address, 'window A');
    const b = mount(ready());
    await waitFor(() => expect(screen.getAllByTestId('remote-session')).toHaveLength(2));
    expect(b.drafts().read(address)).toBeUndefined();
    expect(a.active().hostKey).not.toBe(b.active().hostKey);
    expect(a.active().connection.descriptor.generation).not.toBe(b.active().connection.descriptor.generation);
    b.drafts().save(address, 'window B');
    expect(a.drafts().read(address)?.text).toBe('window A');
    expect(sessionStorage.getItem('mobe.chat.drafts.v1')).toBe(before);
  });

  it.each([false, true])('refreshes a mismatched read and restores it on reconnect (macRemote=%s)', async macRemote => {
    const connected = (generation: string) => ({
      status: 'connected' as const, targetHost: host.targetHost, hosts: [host],
      ...(macRemote ? { bindingScope: 'scope-a' } : {}),
      descriptor: makeDescriptor(generation),
    });
    const initial = connected('1:1');
    const shell = mount(initial, {}, { macRemote });
    await screen.findByTestId('remote-session');
    const first = shell.active().connection;
    const message = '当前与目标电脑存在版本差异，已停用不相容操作（daemon.status）。';
    shell.setState({
      ...initial,
      descriptor: {
        ...initial.descriptor,
        methods: MOBILE_METHODS.map(m => m.name === 'daemon.status' ? { ...m, callable: false, state: 'incompatible' } : m),
      },
      skewNotice: { kind: 'method-incompatible', disabledMethods: ['daemon.status'], message },
    });
    const mismatch = { code: 'VERSION_MISMATCH', dispatch: 'not-dispatched', message: 'revision mismatch' };
    shell.spies.invoke.mockRejectedValueOnce(mismatch);
    await act(async () => {
      await expect(first.client.daemon.status({})).rejects.toMatchObject(mismatch);
    });
    expect(await screen.findByText(message)).toHaveAttribute('role', 'status');
    const limited = shell.active().connection;
    expect(limited).not.toBe(first);
    await expect(first.client.daemon.status({})).rejects.toMatchObject({ code: 'BACKEND_CONNECTION_RETIRED' });
    await expect(limited.client.daemon.status({})).rejects.toMatchObject({
      code: 'METHOD_INCOMPATIBLE', dispatch: 'not-dispatched', diagnostics: { attempts: 0 },
    });
    expect(shell.spies.invoke).toHaveBeenCalledTimes(1);
    expect(shell.spies.connectHost).not.toHaveBeenCalled();
    shell.setState(offline);
    shell.spies.invoke.mockRejectedValueOnce(offline.error);
    await act(async () => {
      await expect(limited.client.message.send({ to: ['agent://a1'], conversationId: 'c.1',
        message: 'hello', summary: 'hello', idempotencyKey: 'unknown-once' })).rejects.toMatchObject({ dispatch: 'unknown' });
    });
    const reconnect = await screen.findByRole('button', { name: '重新连接' });
    const next = connected('3:2');
    shell.setState({ ...next, descriptor: { ...next.descriptor, catalogDigest: `sha256:${'b'.repeat(64)}` } });
    fireEvent.click(reconnect);
    await screen.findByTestId('remote-session');
    expect(screen.queryByText(message)).toBeNull();
    expect(shell.spies.connectHost).toHaveBeenCalledExactlyOnceWith(host.targetHost);
    await expect(limited.client.daemon.status({})).rejects.toMatchObject({ code: 'BACKEND_CONNECTION_RETIRED' });
    await shell.active().connection.client.daemon.status({});
    expect(shell.spies.invoke.mock.calls.map(([, generation, method]) => [generation, method])).toEqual([
      ['1:1', 'daemon.status'], ['1:1', 'message.send'], ['3:2', 'daemon.status'],
    ]);
  });

  it.each(['same', 'owner', 'binding'])('resumes only matching drafts and navigation after a short loss (%s)', async change => {
    const shell = mount(ready());
    await screen.findByTestId('remote-session');
    const first = shell.active();
    first.onPageChange('settings');
    const old = shell.drafts();
    old.save(address, 'original');
    shell.setState(offline);
    shell.spies.invoke.mockRejectedValueOnce(offline.error);
    await act(async () => {
      await expect(first.connection.client.message.send({ to: ['agent://a1'], conversationId: 'c.1',
        message: 'hello', summary: 'hello', idempotencyKey: 'unknown-once' })).rejects.toMatchObject({ dispatch: 'unknown' });
    });
    await screen.findByText('重新连接');
    const next = ready('2', change === 'owner' ? 'u:b' : 'u:a', change === 'binding' ? 'scope-b' : 'scope-a');
    shell.spies.connectHost.mockResolvedValue({ ...next,
      lastReconcile: { settledCount: 1, stillUnknownCount: 2, skippedUnsupportedCount: 3 } });
    await act(async () => { wake(); wake(); });
    await screen.findByTestId('remote-session');
    expect(shell.spies.connectHost).toHaveBeenCalledExactlyOnceWith(host.targetHost);
    expect(shell.spies.invoke).toHaveBeenCalledTimes(1);
    expect(shell.spies.invoke).toHaveBeenCalledWith(host.targetHost, '1', 'message.send', expect.anything());
    expect(screen.getByLabelText('远程电脑')).toHaveTextContent('2 项结果未知');
    expect(shell.active().chatDrafts?.owner).toBe(next.descriptor.ownerScope);
    expect(shell.active().initialPage).toBe(change === 'same' ? 'settings' : 'chat');
    old.save(address, 'late');
    expect(shell.drafts().read(address)?.text).toBe(change === 'same' ? 'original' : undefined);
    expect(old.read(address)).toBeUndefined();
  });

  it('automatically checks a transient loss once without a wake or a replay', async () => {
    const shell = mount(ready());
    await screen.findByTestId('remote-session');
    shell.setState(offline);
    shell.spies.invoke.mockRejectedValueOnce(offline.error);
    shell.spies.connectHost.mockRejectedValueOnce(offline.error);
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    try {
      await act(async () => {
        await expect(shell.active().connection.client.daemon.status({})).rejects.toMatchObject({ dispatch: 'unknown' });
      });
      expect(screen.getByRole('alert')).toHaveTextContent('结果未知');
      await act(async () => { vi.advanceTimersByTime(5000); });
      await act(async () => { vi.advanceTimersByTime(30_000); });
      expect(shell.spies.connectHost).toHaveBeenCalledExactlyOnceWith(host.targetHost);
      expect(shell.spies.invoke).toHaveBeenCalledTimes(1);
      expect(screen.getByText('重新连接')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps the live connection on an unchanged wake and closes on a foreign target', async () => {
    const shell = mount(ready());
    await screen.findByTestId('remote-session');
    const first = shell.active();
    const store = shell.drafts();
    store.save(address, 'original');
    await act(async () => { wake(); wake(); });
    expect(shell.spies.shellState).toHaveBeenCalledTimes(2);
    expect(shell.active().connection).toBe(first.connection);
    shell.setState({ ...ready('2'), targetHost: other, hosts: [{ ...host, targetHost: other }] });
    await act(async () => { wake(); });
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(screen.getByRole('alert')).toHaveTextContent('远程');
    expect(store.read(address)).toBeUndefined();
    await expect(first.connection.client.daemon.status({})).rejects.toMatchObject({ code: 'BACKEND_CONNECTION_RETIRED' });
    expect(shell.spies.invoke).not.toHaveBeenCalled();
  });

  it('disables switching and ignores a stale wake after explicit disconnect', async () => {
    const shell = mount(ready());
    await screen.findByTestId('remote-session');
    const link = shell.active().capabilities.hostLink!;
    await waitFor(() => expect(link.getSnapshot()).toMatchObject({ singleTarget: true, others: [] }));
    act(() => { link.addComputer(); link.switchTo(other); });
    expect(shell.spies.switchHost).not.toHaveBeenCalled();
    expect(screen.getByTestId('remote-session')).toBeInTheDocument();
    let finish!: (state: MobileShellState) => void;
    shell.spies.shellState.mockReturnValueOnce(new Promise<MobileShellState>(resolve => { finish = resolve; }));
    shell.spies.disconnectHost.mockResolvedValue(offline);
    act(wake);
    await act(async () => { link.disconnect(); });
    await screen.findByText('重新连接');
    await act(async () => { finish(ready('2')); wake(); });
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(shell.spies.connectHost).not.toHaveBeenCalled();
  });

  it('ignores old invoke failures, page callbacks and host actions after replacement', async () => {
    const shell = mount(ready());
    await screen.findByTestId('remote-session');
    const old = shell.active();
    let reject!: (reason: unknown) => void;
    shell.spies.invoke.mockReturnValueOnce(new Promise((_, fail) => { reject = fail; }));
    const late = old.connection.client.daemon.status({});
    await waitFor(() => expect(shell.spies.invoke).toHaveBeenCalledTimes(1));
    shell.setState(ready('2'));
    await act(async () => { wake(); });
    expect(shell.active().connection).not.toBe(old.connection);
    shell.spies.shellState.mockClear();
    await act(async () => {
      reject(revoked);
      await expect(late).rejects.toBeDefined();
      old.onPageChange('settings');
      old.capabilities.hostLink!.disconnect();
    });
    expect(shell.spies.shellState).not.toHaveBeenCalled();
    expect(shell.spies.disconnectHost).not.toHaveBeenCalled();
    await expect(shell.active().connection.client.daemon.status({})).resolves.toBeDefined();
    shell.setState(ready('3'));
    await act(async () => { wake(); });
    expect(shell.active().initialPage).toBe('chat');
  });

  it.each(['scope-a', 'scope-b'])('erases revoked drafts and requires a rotated scope on re-pair (%s)', async scope => {
    vi.spyOn(Date, 'now').mockReturnValue(example.expiresAtMs - 1);
    const shell = mount(ready());
    await screen.findByTestId('remote-session');
    const old = shell.drafts();
    old.save(address, 'erase me');
    shell.setState({ ...imported, lastError: revoked });
    shell.spies.invoke.mockRejectedValueOnce(revoked);
    await act(async () => {
      await expect(shell.active().connection.client.daemon.status({})).rejects.toMatchObject({ code: revoked.code });
    });
    await screen.findByText('配对并连接目标电脑');
    expect(old.read(address)).toBeUndefined();
    shell.setState(ready());
    await act(async () => { wake(); });
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(shell.spies.connectHost).not.toHaveBeenCalled();
    shell.spies.importIntro.mockResolvedValue(imported);
    shell.spies.startPairing.mockResolvedValue(pending);
    shell.spies.pollPairing.mockResolvedValue(ready('2', 'u:a', scope));
    submit();
    fireEvent.click(await screen.findByText('立即检查状态'));
    if (scope === 'scope-a') {
      expect(await screen.findByRole('alert')).toHaveTextContent('远程');
      expect(screen.queryByTestId('remote-session')).toBeNull();
      return;
    }
    await screen.findByTestId('remote-session');
    expect(shell.drafts().read(address)).toBeUndefined();
  });

  const missingPair = { code: 'PAIRING_REQUIRED', dispatch: 'not-dispatched', message: 'not paired' } as const;
  async function catalogShell(macRemote: boolean, camera?: QrCamera, scopedPhone = false) {
    const conversationId = `g.${'a'.repeat(26)}`;
    const snapshot = (generation: string) => ({
      ...ready(generation), bindingScope: macRemote || scopedPhone ? 'scope-a' : undefined,
      hosts: macRemote || scopedPhone ? [host] : [host, { ...host, targetHost: other, active: false }],
      descriptor: {
        ...makeDescriptor(generation, 'u:a'), capabilities: ['server-stream'],
        methods: [...MOBILE_METHODS.map(method => generation !== '1' && method.name === 'daemon.status'
          ? { ...method, state: 'not-ready', callable: false } : method),
        { name: 'daemon.subscribe', mode: 'server-stream' as const, state: 'available', callable: true, mutates: false }],
      },
    });
    const notices: string[] = [];
    function History({ connection }: Capture) {
      useLayoutEffect(() => connection.watchHistory!(conversationId, kind => {
        notices.push(kind);
        if (kind === 'reset') void connection.client.conversations.history({ conversationId, mode: 'tail' });
      }), [connection]);
      return null;
    }
    let id = 0;
    let send!: (value: Uint8Array | null) => void;
    let fail!: (error: unknown) => void;
    const open = vi.fn(async (_target: string, generation: string) => `${generation}/${++id}`);
    const close = vi.fn(async (_id: string) => {});
    const shell = mount(snapshot('1'), {
      streamOpen: open, streamClose: close,
      streamRead: () => new Promise((resolve, reject) => { send = resolve; fail = reject; }),
    }, { macRemote, camera }, props => <History {...props} />);
    await screen.findByTestId('remote-session');
    await waitFor(() => expect(send).toBeDefined());
    const frame = (type: string, seq: number, extra = {}) =>
      `event: ${type}\ndata: ${JSON.stringify({ type, seq, epoch: 'e', phase: 'serving', ...extra })}\n\n`;
    const reset = frame('reset', 1, { reason: 'open' });
    const history = (seq: number) => frame('history', seq, { conversationId, version: 'v2' });
    const emit = async (data: string) => { await act(async () => { send(new TextEncoder().encode(data)); }); };
    await emit(reset);
    expect(notices).toEqual(['reset']);
    const old = shell.active();
    const first = `1/${id}`;
    const catalog = async () => {
      await emit(frame('catalog', 2) + history(3));
      expect(close).toHaveBeenCalledWith(first);
      expect(notices).toEqual(['reset']);
      expect(shell.spies.connectHost).toHaveBeenCalledExactlyOnceWith(host.targetHost);
    };
    const verifyLive = async (generation: string, expected = shell.active(), target = host.targetHost) => {
      expect(screen.getByTestId('remote-session').textContent).toBe(expected.hostKey);
      expect(expected.hostKey).not.toBe(old.hostKey);
      expect(shell.active().connection).toBe(expected.connection);
      expect(expected.connection).not.toBe(old.connection);
      expect(open).toHaveBeenLastCalledWith(target, generation, 'daemon.subscribe', { conversationId });
      const before = shell.spies.invoke.mock.calls.length;
      await shell.active().connection.client.conversations.list({});
      expect(shell.spies.invoke).toHaveBeenCalledTimes(before + 1);
      expect(shell.spies.invoke).toHaveBeenLastCalledWith(target, generation, 'conversations.list', {});
      return expected;
    };
    const bufferedCatalog = send.bind(null, new TextEncoder().encode(frame('catalog', 2) + history(3)));
    return { ...shell, old, snapshot, open, close, notices, catalog, bufferedCatalog, reset, history, emit, conversationId, verifyLive,
      end: (refuse: boolean) => act(async () => {
        if (refuse) fail({ code: 'METHOD_NOT_CALLABLE', message: 'refused', dispatch: 'not-dispatched' });
        else send(null);
      }) };
  }

  it.each([false, true])('A1 replaces the catalog and rereads on the next reset (macRemote=%s)', async mac => {
    const s = await catalogShell(mac);
    const before = s.open.mock.calls.length;
    s.spies.connectHost.mockResolvedValueOnce(s.snapshot('2'));
    expect(s.old.connection.methodAccess('daemon.status')).toMatchObject({ available: true });
    await s.catalog();
    expect(s.spies.shellState).toHaveBeenCalledTimes(1);
    const next = s.active().connection;
    expect(next.beginTransition).toBeUndefined();
    expect(next.descriptor.catalogDigest).toBe(s.old.connection.descriptor.catalogDigest);
    expect(next.methodAccess('daemon.status')).toMatchObject({ available: false, code: 'METHOD_NOT_CALLABLE' });
    await expect(s.old.connection.client.daemon.status({})).rejects.toMatchObject({ code: 'BACKEND_CONNECTION_RETIRED' });
    expect(s.open).toHaveBeenCalledTimes(before + 1);
    expect(s.open).toHaveBeenLastCalledWith(host.targetHost, '2', 'daemon.subscribe', { conversationId: s.conversationId });
    await s.emit(s.reset + s.history(2));
    expect(s.notices).toEqual(['reset', 'reset', 'history']);
    expect(s.spies.invoke.mock.calls).toEqual(['1', '2'].map(generation =>
      [host.targetHost, generation, 'conversations.history', { conversationId: s.conversationId, mode: 'tail' }]));
  });

  it.each([false, true])('A1 keeps ordinary history, EOF and refusal local (macRemote=%s)', async mac => {
    for (const refuse of [false, true]) {
      const s = await catalogShell(mac);
      await s.emit(s.history(2));
      await s.end(refuse);
      expect(s.notices).toEqual(['reset', 'history', 'interrupted']);
      expect(s.active().connection).toBe(s.old.connection);
      expect(s.spies.connectHost).not.toHaveBeenCalled();
      s.unmount();
    }
  });

  it.each([false, true])('A1 probes the phone before reopening with backoff (refused=%s)', async refused => {
    const s = await catalogShell(false, undefined, true);
    s.spies.invoke.mockResolvedValueOnce({ running: true });
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    try {
      await s.end(refused);
      expect(s.spies.invoke.mock.calls.map(call => call[2])).toEqual(['conversations.history', 'daemon.status']);
      expect(s.spies.shellState).toHaveBeenCalledTimes(2);
      await act(async () => { await vi.advanceTimersByTimeAsync(199); });
      expect(s.open).toHaveBeenCalledTimes(1);
      await act(async () => { await vi.advanceTimersByTimeAsync(102); });
      expect(s.open.mock.calls.map(call => call[1])).toEqual(['1', '1']);
      expect(s.active().connection).toBe(s.old.connection);
      expect(s.spies.connectHost).not.toHaveBeenCalled();
    } finally { s.unmount(); vi.useRealTimers(); }
  });

  it.each([false, true])('A2 ignores a late catalog result after disconnect and manual reconnect (macRemote=%s)', async mac => {
    const s = await catalogShell(mac);
    let finish!: (next: MobileShellState) => void;
    s.spies.connectHost.mockReturnValueOnce(new Promise(resolve => { finish = resolve; })).mockResolvedValueOnce(s.snapshot('3'));
    await s.catalog();
    await act(async () => { wake(); wake(); });
    expect(s.spies.shellState).toHaveBeenCalledTimes(1);
    await expect(s.old.connection.client.daemon.status({})).rejects.toMatchObject({ code: 'BACKEND_CONNECTION_RETIRED' });
    s.spies.disconnectHost.mockResolvedValueOnce(offline);
    await act(async () => { s.old.capabilities.hostLink!.disconnect(); });
    if (!mac) expect(screen.getByText('配对并连接目标电脑')).toBeInTheDocument();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: mac ? '重新连接' : '连接' })); });
    const manual = await s.verifyLive('3');
    await act(async () => { finish(s.snapshot('2')); });
    await s.verifyLive('3', manual);
    expect(s.spies.connectHost.mock.calls).toEqual([[host.targetHost], [host.targetHost]]);
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1', '3']);
  });

  async function scopedCatalog() {
    const s = await catalogShell(false, undefined, true);
    const oldStore = s.drafts();
    const route = { page: 'chat', conversationId: address[2] } as const;
    s.old.onRouteChange!(route);
    oldStore.confirmOwner('user:op');
    oldStore.confirmConversation(address, 'team', 'doc');
    oldStore.save(address, 'unsent');
    expect(oldStore.read(address)?.text).toBe('unsent');
    const verifyDraft = (resume: boolean) => {
      const store = s.drafts();
      expect(store).not.toBe(oldStore);
      expect(s.active().initialRoute).toEqual(resume ? route : undefined);
      store.confirmOwner('user:op');
      expect(store.read(address)).toBeUndefined();
      store.confirmConversation(address, 'team', 'doc');
      expect(store.read(address)?.text).toBe(resume ? 'unsent' : undefined);
      expect(s.spies.invoke.mock.calls.filter(call => ['message.send', 'conversations.post'].includes(call[2]))).toEqual([]);
    };
    return { ...s, oldStore, verifyDraft };
  }

  it.each(['manual', 'timer', 'wake'])('A2 rejects a retired catalog generation again on %s retry', async trigger => {
    const s = await scopedCatalog();
    s.spies.connectHost.mockResolvedValueOnce(s.snapshot('1')).mockResolvedValueOnce(s.snapshot('1'))
      .mockResolvedValueOnce(s.snapshot('2'));
    const offlineOnly = () => {
      expect(screen.queryByTestId('remote-session')).toBeNull();
      expect(screen.getByRole('button', { name: '重新连接' })).toBeEnabled();
      expect(s.oldStore.read(address)).toBeUndefined();
      expect(s.open.mock.calls.map(call => call[1])).toEqual(['1']);
    };
    const retry = (ms: number) => act(async () => {
      if (trigger === 'timer') await vi.advanceTimersByTimeAsync(ms);
      else if (trigger === 'wake') wake();
      else fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
    });
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    try {
      await s.catalog();
      offlineOnly();
      await retry(3000);
      expect(s.spies.connectHost).toHaveBeenCalledTimes(2);
      offlineOnly();
      await retry(6000);
      expect(s.spies.connectHost.mock.calls).toEqual([[host.targetHost], [host.targetHost], [host.targetHost]]);
      await s.verifyLive('2');
      s.verifyDraft(true);
      expect(s.open.mock.calls.map(call => call[1])).toEqual(['1', '2']);
    } finally { s.unmount(); vi.useRealTimers(); }
  });

  it.each(['removed', 'unpaired', 'second'])('A2 uses the catalog offline host list when the change is %s', async change => {
    const s = await scopedCatalog();
    const retire = vi.spyOn(s.oldStore, 'retire');
    const a = { ...host, label: 'Latest A', active: false, paired: change === 'second' };
    const b = { ...host, label: 'Second', targetHost: other, active: false };
    const hosts = change === 'removed' ? [] : change === 'unpaired' ? [a] : [a, b];
    s.spies.connectHost.mockResolvedValueOnce({ ...offline, hosts }).mockResolvedValueOnce(s.snapshot('2'));
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    try {
      await s.catalog();
      expect(s.oldStore.read(address)).toBeUndefined();
      await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
      await act(async () => { wake(); });
      expect(s.spies.connectHost).toHaveBeenCalledTimes(1);
      expect(screen.queryByTestId('remote-session')).toBeNull();
      expect(s.open.mock.calls.map(call => call[1])).toEqual(['1']);
      const reconnect = screen.queryByRole('button', { name: '重新连接' });
      if (change === 'second') {
        expect(reconnect).toBeEnabled();
        expect(retire).not.toHaveBeenCalled();
      } else {
        expect(reconnect).toBeNull();
        expect(retire).toHaveBeenCalledWith(true);
      }
      if (change === 'removed') expect(screen.getByRole('alert')).not.toHaveTextContent(host.label);
      else expect(screen.getByRole('alert')).toHaveTextContent('Latest A');
      fireEvent.click(screen.getByRole('button', { name: '管理或配对电脑' }));
      const buttons = screen.queryAllByRole('button', { name: '连接' });
      if (change === 'second') {
        expect(buttons).toHaveLength(2);
        expect(buttons[0].closest('li')).toHaveTextContent('Latest A');
        expect(buttons[1].closest('li')).toHaveTextContent('Second');
        await act(async () => { fireEvent.click(buttons[0]); });
      } else {
        expect(buttons).toHaveLength(0);
        vi.spyOn(Date, 'now').mockReturnValue(example.expiresAtMs - 60_000);
        s.spies.importIntro.mockResolvedValueOnce(imported);
        s.spies.startPairing.mockResolvedValueOnce(pending);
        s.spies.pollPairing.mockResolvedValueOnce(s.snapshot('2'));
        fireEvent.change(screen.getByLabelText('引介码 JSON'), { target: { value: example.introCode } });
        await act(async () => { fireEvent.click(screen.getByText('导入引介码')); });
        fireEvent.change(screen.getByLabelText('8 位配对短码或配对码 JSON'), { target: { value: '4821 3057' } });
        await act(async () => { fireEvent.click(screen.getByText('发起配对')); });
        await act(async () => { fireEvent.click(screen.getByText('立即检查状态')); });
      }
      await s.verifyLive('2');
      s.verifyDraft(change === 'second');
      expect(s.open.mock.calls.map(call => call[1])).toEqual(['1', '2']);
    } finally { s.unmount(); vi.useRealTimers(); }
  });

  it.each(['2', '1'])('A2 ignores a buffered catalog after accepting a projected phone snapshot in generation %s', async generation => {
    const s = await scopedCatalog();
    const read = heldState();
    const projected = s.snapshot('2');
    const next = { ...projected, descriptor: { ...projected.descriptor, generation } };
    s.spies.invoke.mockResolvedValueOnce({ running: true });
    s.spies.shellState.mockReturnValueOnce(read.promise);
    await act(async () => { wake(); });
    expect(s.spies.shellState).toHaveBeenCalledTimes(2);
    await act(async () => {
      read.resolve(next);
      await read.promise;
      expect(s.oldStore.read(address)).toBeUndefined();
      expect(s.active().connection).toBe(s.old.connection);
      s.bufferedCatalog();
    });
    expect(s.spies.connectHost).not.toHaveBeenCalled();
    expect(s.notices).toEqual(['reset']);
    expect(s.close).toHaveBeenCalledExactlyOnceWith('1/1');
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1', generation]);
    const live = s.active();
    expect(live.connection).not.toBe(s.old.connection);
    expect(live.connection.methodAccess('daemon.status').available).toBe(false);
    if (generation === '2') await s.verifyLive('2', live);
    else {
      expect(screen.getByTestId('remote-session').textContent).toBe(s.old.hostKey);
      await live.connection.client.conversations.list({});
      expect(s.spies.invoke).toHaveBeenLastCalledWith(host.targetHost, '1', 'conversations.list', {});
    }
    s.verifyDraft(true);
    const store = live.chatDrafts!.store;
    store.save(address, 'new input');
    expect(store.read(address)?.text).toBe('new input');
  });

  it.each(['new', 'same', 'reject'])('A2 fences an ordinary version refresh before phone layout commits (%s)', async result => {
    const s = await scopedCatalog();
    const stale = heldState();
    const probe = heldState();
    const generation = result === 'same' ? '1' : '2';
    const next = { ...s.snapshot('2'), descriptor: { ...s.snapshot('2').descriptor, generation } };
    s.spies.shellState.mockReturnValueOnce(stale.promise).mockReturnValueOnce(probe.promise);
    s.spies.invoke.mockRejectedValueOnce({ ...missingPair, code: 'VERSION_MISMATCH' }).mockResolvedValueOnce({ running: true });
    await act(async () => {
      await expect(s.old.connection.client.conversations.list({})).rejects.toMatchObject({ code: 'VERSION_MISMATCH' });
    });
    expect(s.spies.shellState).toHaveBeenCalledTimes(2);
    await act(async () => { wake(); });
    expect(s.spies.shellState).toHaveBeenCalledTimes(3);
    await act(async () => {
      probe.resolve(next);
      await probe.promise;
      expect(s.oldStore.read(address)).toBeUndefined();
      expect(s.active().connection).toBe(s.old.connection);
      if (result === 'reject') stale.reject({ ...offline.error, message: 'obsolete read' });
      else stale.resolve(s.snapshot('1'));
      await stale.promise.catch(() => {});
      expect(s.active().connection).toBe(s.old.connection);
    });
    const live = s.active();
    expect(live.connection).not.toBe(s.old.connection);
    expect(live.connection.methodAccess('daemon.status').available).toBe(false);
    expect(screen.getByTestId('remote-session').textContent).toBe(`${host.targetHost}:${generation}`);
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1', generation]);
    expect(s.close).toHaveBeenCalledExactlyOnceWith('1/1');
    await live.connection.client.conversations.list({});
    expect(s.spies.invoke).toHaveBeenLastCalledWith(host.targetHost, generation, 'conversations.list', {});
    s.verifyDraft(true);
    s.spies.shellState.mockResolvedValueOnce(next);
    await act(async () => { wake(); });
    expect(screen.getByText('需要重新核实配对')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('请重新连接以核实配对');
    expect(screen.queryByText(/obsolete read/)).toBeNull();
    expect(s.spies.connectHost).not.toHaveBeenCalled();
  });

  it('A2 preserves a new phone draft and route when a retired write settles unknown', async () => {
    const s = await scopedCatalog();
    const old = heldState();
    s.spies.invoke.mockReturnValueOnce(old.promise);
    const write = s.old.connection.client.message.send({ to: ['agent://a1'], conversationId: s.conversationId,
      message: 'hello', summary: 'hello', idempotencyKey: 'sent-once' });
    s.spies.connectHost.mockResolvedValueOnce(s.snapshot('2'));
    await s.catalog();
    const live = await s.verifyLive('2');
    const store = s.drafts();
    store.confirmOwner('user:op');
    store.confirmConversation(address, 'team', 'doc');
    store.save(address, 'new input');
    await act(async () => {
      old.reject(offline.error);
      await expect(write).rejects.toMatchObject({ dispatch: 'unknown' });
    });
    await s.verifyLive('2', live);
    expect(store.read(address)?.text).toBe('new input');
    expect(s.active().initialRoute).toEqual({ page: 'chat', conversationId: address[2] });
    expect(s.spies.invoke.mock.calls.map(call => call[2])).toEqual([
      'conversations.history', 'message.send', 'conversations.list', 'conversations.list',
    ]);
    expect(s.spies.shellState).toHaveBeenCalledTimes(1);
  });

  it.each(['status', 'snapshot', 'skew'])('A2 ignores a late scoped phone %s after catalog recovery', async stage => {
    const s = await scopedCatalog();
    const probe = heldState();
    if (stage === 'snapshot') {
      s.spies.invoke.mockResolvedValueOnce({ running: true });
      s.spies.shellState.mockReturnValueOnce(probe.promise);
    } else s.spies.invoke.mockReturnValueOnce(probe.promise);
    await act(async () => { wake(); });
    expect(s.spies.invoke).toHaveBeenLastCalledWith(host.targetHost, '1', 'daemon.status', {});
    const reads = stage === 'snapshot' ? 2 : 1;
    expect(s.spies.shellState).toHaveBeenCalledTimes(reads);
    const handshake = heldState();
    s.spies.connectHost.mockReturnValueOnce(handshake.promise);
    await s.catalog();
    expect(s.oldStore.read(address)).toBeUndefined();
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(screen.getByText('正在重新连接…')).toBeInTheDocument();
    s.old.onRouteChange!({ page: 'chat', conversationId: 'stale' });
    s.oldStore.save(address, 'old input');
    await act(async () => { handshake.resolve(s.snapshot('2')); });
    const live = await s.verifyLive('2');
    await act(async () => {
      if (stage === 'skew') probe.reject({ ...missingPair, code: 'METHOD_INCOMPATIBLE' });
      else if (stage === 'snapshot') probe.resolve({ ...s.snapshot('1'), bindingScope: 'other' });
      else probe.reject(offline.error);
    });
    await s.verifyLive('2', live);
    s.verifyDraft(true);
    expect(s.spies.shellState).toHaveBeenCalledTimes(reads);
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1', '2']);
    expect(s.spies.connectHost).toHaveBeenCalledTimes(1);
  });

  it('A2 keeps verification manual across a paired timeout until a status-capable handshake', async () => {
    const s = await scopedCatalog();
    const restored = { ...s.snapshot('1'), descriptor: { ...s.snapshot('1').descriptor, generation: '3' } };
    s.spies.connectHost.mockResolvedValueOnce(s.snapshot('2')).mockResolvedValueOnce(restored);
    await s.catalog();
    s.spies.shellState.mockResolvedValueOnce(offline).mockResolvedValueOnce(restored);
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    try {
      await act(async () => { wake(); });
      expect(s.spies.shellState).toHaveBeenCalledTimes(2);
      await act(async () => { wake(); await vi.advanceTimersByTimeAsync(60_000); });
      expect(screen.getByText('需要重新核实配对')).toBeInTheDocument();
      expect(s.spies.connectHost).toHaveBeenCalledTimes(1);
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重新连接' })); });
      const live = await s.verifyLive('3');
      s.spies.invoke.mockResolvedValueOnce({ running: true });
      await act(async () => { wake(); });
      expect(s.spies.invoke).toHaveBeenLastCalledWith(host.targetHost, '3', 'daemon.status', {});
      expect(s.spies.shellState).toHaveBeenCalledTimes(3);
      await s.verifyLive('3', live);
      s.verifyDraft(true);
      expect(s.open.mock.calls.map(call => call[1])).toEqual(['1', '2', '3']);
    } finally { vi.useRealTimers(); }
  });

  it.each(['same', 'owner', 'binding'])('A2 keeps a recovered phone offline when verification is disabled (%s)', async change => {
    const s = await scopedCatalog();
    s.spies.connectHost.mockResolvedValueOnce(s.snapshot('2')).mockResolvedValueOnce(s.snapshot('3'));
    await s.catalog();
    await s.verifyLive('2');
    const held = s.drafts();
    held.confirmOwner('user:op');
    held.confirmConversation(address, 'team', 'doc');
    expect(held.read(address)?.text).toBe('unsent');
    const local = s.snapshot('local');
    const refresh = heldState();
    s.spies.shellState.mockReturnValueOnce(refresh.promise);
    await act(async () => { wake(); });
    expect(screen.getByText('需要重新核实配对')).toBeInTheDocument();
    expect(held.read(address)).toBeUndefined();
    expect(s.spies.shellState).toHaveBeenCalledTimes(2);
    await act(async () => { refresh.resolve({ ...local,
      ...(change === 'owner' ? { descriptor: { ...local.descriptor, ownerScope: 'u:b' } } : {}),
      ...(change === 'binding' ? { bindingScope: 'other' } : {}),
    }); });
    await act(async () => { wake(); });
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(s.spies.connectHost).toHaveBeenCalledTimes(1);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: change === 'same' ? '重新连接' : '连接' })); });
    await s.verifyLive('3');
    s.verifyDraft(change === 'same');
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1', '2', '3']);
  });

  it.each(['owner', 'binding'])('A2 discards the suspended phone draft on catalog %s change even if the old scope returns', async change => {
    const s = await scopedCatalog();
    const next = s.snapshot('2');
    s.spies.connectHost.mockResolvedValueOnce(change === 'binding' ? { ...next, bindingScope: 'other' }
      : { ...next, descriptor: { ...next.descriptor, ownerScope: 'u:b' } }).mockResolvedValueOnce(s.snapshot('3'));
    await s.catalog();
    await act(async () => { wake(); });
    expect(s.oldStore.read(address)).toBeUndefined();
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(s.spies.connectHost).toHaveBeenCalledTimes(1);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重新连接' })); });
    await s.verifyLive('3');
    s.verifyDraft(false);
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1', '3']);
  });

  it('A2 supersedes a stale Mac wake and preserves a late unknown write without replay', async () => {
    const s = await catalogShell(true);
    let finish!: (next: MobileShellState) => void;
    let fail!: (error: unknown) => void;
    s.spies.shellState.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    s.spies.invoke.mockReturnValueOnce(new Promise((_, reject) => { fail = reject; }));
    const write = s.old.connection.client.message.send({ to: ['agent://a1'], conversationId: s.conversationId,
      message: 'hello', summary: 'hello', idempotencyKey: 'sent-once' });
    expect(s.spies.shellState).toHaveBeenCalledTimes(1);
    act(wake);
    expect(s.spies.shellState).toHaveBeenCalledTimes(2);
    expect(s.spies.invoke).toHaveBeenLastCalledWith(host.targetHost, '1', 'message.send', expect.anything());
    s.spies.connectHost.mockResolvedValueOnce(s.snapshot('2'));
    await s.catalog();
    const latest = await s.verifyLive('2');
    await act(async () => { finish(offline); });
    await s.verifyLive('2', latest);
    await act(async () => {
      fail(offline.error);
      await expect(write).rejects.toMatchObject({ dispatch: 'unknown' });
    });
    await s.verifyLive('2', latest);
    expect(s.spies.shellState).toHaveBeenCalledTimes(2);
    expect(s.spies.connectHost).toHaveBeenCalledTimes(1);
    expect(s.spies.invoke.mock.calls.map(call => call[2])).toEqual([
      'conversations.history', 'message.send', 'conversations.list', 'conversations.list', 'conversations.list',
    ]);
  });

  it.each([false, true])('A2 honors revocation while the catalog handshake is pending (macRemote=%s)', async mac => {
    const s = await catalogShell(mac);
    let finish!: (next: MobileShellState) => void;
    let fail!: (error: unknown) => void;
    s.spies.invoke.mockReturnValueOnce(new Promise((_, reject) => { fail = reject; }));
    const pending = s.old.connection.client.daemon.status({});
    s.spies.connectHost.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await s.catalog();
    await act(async () => {
      fail(revoked);
      await expect(pending).rejects.toMatchObject({ code: revoked.code });
    });
    expect(screen.getByText('配对并连接目标电脑')).toBeInTheDocument();
    await act(async () => { finish(s.snapshot('2')); wake(); });
    expect(screen.getByText('配对并连接目标电脑')).toBeInTheDocument();
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1']);
    expect(s.spies.connectHost).toHaveBeenCalledTimes(1);
  });

  it('A2 keeps the selected phone host after a late catalog failure', async () => {
    const s = await catalogShell(false);
    let fail!: (error: unknown) => void;
    s.spies.connectHost.mockReturnValueOnce(new Promise((_, reject) => { fail = reject; }));
    await s.catalog();
    s.spies.switchHost.mockResolvedValueOnce({ ...s.snapshot('3'), targetHost: other, hosts: [{ ...host, targetHost: other }] });
    await act(async () => { s.old.capabilities.hostLink!.switchTo(other); });
    const selected = await s.verifyLive('3', s.active(), other);
    await act(async () => { fail(revoked); });
    expect(s.active().hostKey).toBe(`${other}:3`);
    await s.verifyLive('3', selected, other);
    expect(s.spies.shellState).toHaveBeenCalledTimes(1);
  });

  it.each(['manual', 'scan'])('A2 imports only phone hosts after a foreign owner was refused (%s)', async path => {
    await importDuringRecovery(path, 'refused');
  });

  it.each(['manual', 'scan'])('A2 preserves a pending handshake across an old phone import (%s)', async path => {
    await importDuringRecovery(path, 'recovering');
  });

  it('A2 clears the old recovery notice when a scanned pairing is confirmed first', async () => {
    await importDuringRecovery('scan', 'pairing');
  });

  async function importDuringRecovery(path: string, order: 'refused' | 'recovering' | 'pairing') {
    const refused = order === 'refused';
    const added = { ...host, targetHost: `h.${'c'.repeat(26)}`, label: 'New', paired: false, active: false };
    const link = example.pairingLink.replace(host.targetHost, added.targetHost);
    const camera = { available: () => true, start: async () => () => {}, readFrame: () => link };
    vi.spyOn(Date, 'now').mockReturnValue(example.expiresAtMs - 60_000);
    const s = await catalogShell(false, camera);
    const next = s.snapshot('2');
    const cached = refused ? { ...next, descriptor: { ...next.descriptor, ownerScope: 'u:foreign' } } : s.snapshot('1');
    let finish!: (value: MobileShellState) => void;
    if (refused) s.spies.connectHost.mockResolvedValueOnce(cached);
    else s.spies.connectHost.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await s.catalog();
    if (refused) fireEvent.click(screen.getByText('管理或配对电脑'));
    else act(() => { s.old.capabilities.hostLink!.addComputer(); });
    expect(screen.getByText('配对并连接目标电脑')).toBeInTheDocument();
    const hosts = [...cached.hosts, added];
    const waiting = { ...pending, targetHost: added.targetHost, hosts };
    s.spies.importIntro.mockResolvedValueOnce({ ...cached, hosts });
    if (path === 'manual') {
      fireEvent.change(screen.getByLabelText('引介码 JSON'), { target: { value: example.introCode.replace(host.targetHost, added.targetHost) } });
      await act(async () => { fireEvent.click(screen.getByText('导入引介码')); });
      expect(s.spies.startPairing).not.toHaveBeenCalled();
    } else {
      if (order === 'pairing') s.spies.startPairing.mockResolvedValueOnce(waiting);
      else s.spies.startPairing.mockRejectedValueOnce({ code: 'PAIRING_REJECTED', message: 'retry scan', dispatch: 'not-dispatched' });
      vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
      try {
        fireEvent.click(screen.getByRole('button', { name: '扫码配对' }));
        await screen.findByText('对准电脑上的配对二维码。');
        await act(async () => { vi.advanceTimersByTime(300); });
        expect(s.spies.startPairing).toHaveBeenCalledExactlyOnceWith(added.targetHost, expect.any(String), expect.any(String));
        if (order !== 'pairing') expect(screen.getByRole('alert')).toHaveTextContent('retry scan');
      } finally { vi.useRealTimers(); }
    }
    expect(s.spies.importIntro).toHaveBeenCalledTimes(1);
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1']);
    expect(screen.queryByText('返回当前会话')).toBeNull();
    expect(screen.queryByTestId('remote-session')).toBeNull();
    if (order !== 'pairing') {
      expect(screen.getByText(`New (${added.targetHost})`)).toBeInTheDocument();
      fireEvent.change(screen.getByLabelText('选择配对目标电脑'), { target: { value: added.targetHost } });
    }
    if (refused) {
      s.spies.startPairing.mockResolvedValueOnce(waiting);
      fireEvent.change(screen.getByLabelText('8 位配对短码或配对码 JSON'), { target: { value: '4821 3057' } });
      await act(async () => { fireEvent.click(screen.getByText('发起配对')); });
      expect(s.spies.startPairing).toHaveBeenLastCalledWith(added.targetHost, '4821 3057', expect.any(String));
    }
    if (order === 'recovering') {
      await act(async () => { finish(next); });
      expect(screen.getByLabelText('选择配对目标电脑')).toHaveValue(added.targetHost);
      await act(async () => { fireEvent.click(screen.getByText('返回当前会话')); });
      await s.verifyLive('2');
    } else {
      expect(screen.getByText('等待目标电脑确认')).toBeInTheDocument();
      s.spies.pollPairing.mockResolvedValueOnce({ ...s.snapshot('3'), targetHost: added.targetHost,
        hosts: [{ ...added, paired: true, active: true }] });
      await act(async () => { fireEvent.click(screen.getByText('立即检查状态')); });
      const paired = await s.verifyLive('3', s.active(), added.targetHost);
      expect(screen.queryByText('正在重新连接…')).toBeNull();
      if (order === 'pairing') {
        await act(async () => { finish(next); });
        await s.verifyLive('3', paired, added.targetHost);
      }
    }
    expect(s.spies.connectHost).toHaveBeenCalledTimes(1);
    expect(s.open.mock.calls.slice(1).every(call => call[1] === (order === 'recovering' ? '2' : '3'))).toBe(true);
  }

  it('A2 refuses a switch that returns the previous phone target', async () => {
    const s = await catalogShell(false);
    let finish!: (value: MobileShellState) => void;
    s.spies.connectHost.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await s.catalog();
    s.spies.switchHost.mockResolvedValueOnce(s.snapshot('1'));
    await act(async () => { s.old.capabilities.hostLink!.switchTo(other); });
    expect(s.spies.switchHost).toHaveBeenCalledExactlyOnceWith(other);
    await act(async () => { finish(s.snapshot('2')); });
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1']);
    expect(screen.getByRole('button', { name: '重新连接' })).toBeEnabled();
    s.spies.connectHost.mockResolvedValueOnce({ ...s.snapshot('3'), targetHost: other, hosts: [{ ...host, targetHost: other }] });
    await act(async () => { fireEvent.click(screen.getByText('重新连接')); });
    expect(s.spies.connectHost).toHaveBeenLastCalledWith(other);
    await s.verifyLive('3', s.active(), other);
  });

  it.each([false, true])('A2 drops a pending handshake on unmount (macRemote=%s)', async mac => {
    const s = await catalogShell(mac);
    let finish!: (value: MobileShellState) => void;
    s.spies.connectHost.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await s.catalog();
    s.unmount();
    await act(async () => { finish(s.snapshot('2')); wake(); });
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(s.spies.shellState).toHaveBeenCalledTimes(1);
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1']);
  });

  it('A1 gives a mounted catalog handler priority over ordinary supervision', async () => {
    const s = await catalogShell(false);
    const check = vi.fn(async () => false);
    const stop = superviseStream(s.old.connection, check);
    s.spies.connectHost.mockResolvedValueOnce(s.snapshot('2'));
    await s.catalog();
    expect(check).not.toHaveBeenCalled();
    await s.verifyLive('2');
    stop?.();
  });

  async function earlyStream(end: string) {
    const stream = vi.fn(async (_method: string, _params: object, _signal: AbortSignal, receive: (data: Uint8Array) => void) => {
      if (end === 'catalog') receive(new TextEncoder().encode(
        'event: reset\ndata: {"type":"reset","seq":1,"epoch":"e","phase":"serving","reason":"open"}\n\n'
        + 'event: catalog\ndata: {"type":"catalog","seq":2,"epoch":"e","phase":"serving"}\n\n'));
      return 'refused' as const;
    });
    const connection = createBackendConnection({ invoke: vi.fn(), stream }, { ...makeDescriptor('1'),
      methods: [...MOBILE_METHODS, { name: 'daemon.subscribe', mode: 'server-stream', callable: true, state: 'available', mutates: false }] });
    await act(async () => {});
    expect(stream).toHaveBeenCalledTimes(1);
    return connection;
  }

  it.each(['install', 'retire'])('A1 settles an early catalog only once before fallback (%s)', async action => {
    const connection = await earlyStream('catalog');
    const check = vi.fn(async () => false);
    const recover = vi.fn();
    try {
      superviseStream(connection, check);
      if (action === 'retire') connection.retire();
      if ('onCatalogChange' in connections && typeof connections.onCatalogChange === 'function') {
        connections.onCatalogChange(connection, recover);
      }
      await act(async () => {});
      expect(recover).toHaveBeenCalledTimes(action === 'install' ? 1 : 0);
      expect(check).not.toHaveBeenCalled();
    } finally { connection.retire(); }
  });

  it.each(['catalog', 'refused'])('A1 defers only early catalog fallback during registration (%s)', async end => {
    const check = vi.fn(async () => false);
    const connection = await earlyStream(end);
    try {
      const stop = superviseStream(connection, check);
      expect(check).toHaveBeenCalledTimes(end === 'catalog' ? 0 : 1);
      await act(async () => {});
      expect(check).toHaveBeenCalledTimes(1);
      stop?.();
    } finally { connection.retire(); }
  });

  it.each(['switch', 'disconnect', 'cached'])('A2 keeps a retired phone offline after failed %s', async action => {
    const s = await catalogShell(false);
    let finish!: (next: MobileShellState) => void;
    s.spies.connectHost.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await s.catalog();
    s.spies.switchHost.mockRejectedValueOnce(offline.error);
    if (action === 'disconnect') s.spies.disconnectHost.mockRejectedValueOnce(offline.error);
    const link = s.old.capabilities.hostLink!;
    await act(async () => { if (action === 'switch') link.switchTo(other); else link.disconnect(); });
    await act(async () => { finish(s.snapshot('2')); });
    expect(screen.queryByTestId('remote-session')).toBeNull();
    if (action === 'switch') expect(screen.getByRole('button', { name: '重新连接' })).toBeEnabled();
    else {
      expect(screen.getByText('配对并连接目标电脑')).toBeInTheDocument();
      expect(screen.getAllByRole('button', { name: '连接' })[0]).toBeEnabled();
      expect(screen.queryByText('返回当前会话')).toBeNull();
    }
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1']);
  });

  it.each([false, true])('A2 rejects stale or foreign catalog snapshots and revocation (macRemote=%s)', async mac => {
    for (const change of ['generation', 'target', 'owner', 'revoked', ...(mac ? ['binding'] : [])]) {
      const s = await catalogShell(mac);
      const next = s.snapshot(change === 'generation' ? '1' : '2');
      if (change === 'revoked') s.spies.connectHost.mockRejectedValueOnce(revoked);
      else s.spies.connectHost.mockResolvedValueOnce({ ...next,
        ...(change === 'target' ? { targetHost: other, hosts: [{ ...host, targetHost: other }] } : {}),
        ...(change === 'owner' ? { descriptor: { ...next.descriptor, ownerScope: 'u:b' } } : {}),
        ...(change === 'binding' ? { bindingScope: 'scope-b' } : {}),
      });
      await s.catalog();
      await act(async () => { wake(); });
      expect(screen.queryByTestId('remote-session')).toBeNull();
      if (change === 'revoked') expect(screen.getByText('配对并连接目标电脑')).toBeInTheDocument();
      expect(s.spies.connectHost).toHaveBeenCalledTimes(1);
      expect(s.open.mock.calls.map(call => call[1])).toEqual(['1']);
      s.unmount();
    }
  });

  it.each([false, true])('A2 allows a manual retry after a catalog failure without trusting cached state (macRemote=%s)', async mac => {
    const s = await catalogShell(mac);
    s.spies.connectHost.mockRejectedValueOnce(offline.error).mockResolvedValueOnce(s.snapshot('2'));
    await s.catalog();
    await act(async () => { wake(); });
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(s.spies.connectHost).toHaveBeenCalledTimes(1);
    await act(async () => { fireEvent.click(screen.getByText('重新连接')); });
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1', '2']);
  });

  function heldState() {
    let resolve!: (next: MobileShellState) => void;
    let reject!: (error: unknown) => void;
    const promise = new Promise<MobileShellState>((accept, fail) => { resolve = accept; reject = fail; });
    return { promise, resolve, reject };
  }

  async function scanPhoneLink() {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      fireEvent.click(screen.getByRole('button', { name: '扫码配对' }));
      await screen.findByText('对准电脑上的配对二维码。');
      await act(async () => { vi.advanceTimersByTime(300); });
    } finally { vi.useRealTimers(); }
  }

  async function managementBaseline(s: Awaited<ReturnType<typeof catalogShell>>) {
    await waitFor(() => expect(s.open).toHaveBeenCalledTimes(2));
    expect(s.open.mock.calls).toStrictEqual([
      [host.targetHost, '1', 'daemon.subscribe', { conversationId: s.conversationId }],
      [host.targetHost, '1', 'daemon.subscribe', {}],
    ]);
    expect(s.close).toHaveBeenCalledExactlyOnceWith('1/1');
    expect(s.close.mock.invocationCallOrder[0]).toBeLessThan(s.open.mock.invocationCallOrder[1]);
    return s.open.mock.calls.length;
  }

  async function phonePairingPage(withCatalog = true) {
    const added = { ...host, targetHost: `h.${'c'.repeat(26)}`, label: 'New', active: false, paired: false };
    const link = example.pairingLink.replace(host.targetHost, added.targetHost);
    const clock = vi.spyOn(Date, 'now').mockReturnValue(example.expiresAtMs - 60_000);
    const s = await catalogShell(false, { available: () => true, start: async () => () => {}, readFrame: () => link });
    const recovery = heldState();
    if (withCatalog) {
      s.spies.connectHost.mockReturnValueOnce(recovery.promise);
      await s.catalog();
    }
    const actions = s.old.capabilities.hostLink!;
    act(() => { actions.addComputer(); });
    const baseline = withCatalog ? 0 : await managementBaseline(s);
    const cached = s.snapshot('1');
    const hosts = [...cached.hosts, added];
    const waiting = { ...pending, hosts, targetHost: added.targetHost };
    const confirmed = { ...s.snapshot('3'), targetHost: added.targetHost, hosts: [{ ...added, paired: true, active: true }] };
    const start = async (path = 'manual') => {
      s.spies.importIntro.mockResolvedValueOnce({ ...cached, hosts });
      if (path === 'scan') await scanPhoneLink();
      else {
        fireEvent.change(screen.getByLabelText('引介码 JSON'), { target: { value: example.introCode.replace(host.targetHost, added.targetHost) } });
        await act(async () => { fireEvent.click(screen.getByText('导入引介码')); });
        fireEvent.change(screen.getByLabelText('选择配对目标电脑'), { target: { value: added.targetHost } });
        fireEvent.change(screen.getByLabelText('8 位配对短码或配对码 JSON'), { target: { value: '4821 3057' } });
        await act(async () => { fireEvent.click(screen.getByText('发起配对')); });
      }
      expect(s.spies.startPairing).toHaveBeenCalledExactlyOnceWith(added.targetHost, expect.any(String), expect.any(String));
    };
    return { ...s, actions, clock, start, waiting, confirmed, recovery, baseline };
  }

  it.each(['manual', 'timer'])('A2 shares a phone poll across both triggers with %s first', async first => {
    const s = await phonePairingPage();
    const request = heldState();
    const approval = heldState();
    s.spies.startPairing.mockResolvedValueOnce(s.waiting);
    s.spies.pollPairing.mockReturnValueOnce(request.promise).mockReturnValueOnce(approval.promise);
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      await s.start();
      const manual = () => fireEvent.click(screen.getByText('立即检查状态'));
      const tick = () => act(() => { vi.advanceTimersByTime(60_000); });
      if (first === 'manual') manual(); else tick();
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(1);
      if (first === 'manual') tick();
      else {
        expect(screen.getByRole('button', { name: '立即检查状态' })).toBeEnabled();
        manual();
      }
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(1);
      expect(screen.getByRole('button', { name: '立即检查状态' })).toBeDisabled();
      await act(async () => { request.resolve({ ...s.waiting, daemonVersion: 'updated' }); });
      expect(screen.getByText(/updated/)).toBeInTheDocument();
      expect(screen.getByRole('button', { name: '立即检查状态' })).toBeEnabled();
      tick();
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(2);
      await act(async () => { approval.resolve(s.confirmed); });
      const current = await s.verifyLive('3', s.active(), s.confirmed.targetHost);
      await act(async () => { s.recovery.resolve(s.snapshot('2')); });
      tick();
      await s.verifyLive('3', current, s.confirmed.targetHost);
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(2);
      expect(s.open.mock.calls.map(call => call[1])).toEqual(['1', '3']);
    } finally { vi.useRealTimers(); }
  });

  it.each(['pending', 'cached'])('A2 preserves a phone approval across a delayed %s status refresh', async result => {
    const s = await phonePairingPage();
    const refresh = heldState();
    const approval = heldState();
    s.spies.startPairing.mockResolvedValueOnce(s.waiting);
    s.spies.shellState.mockReturnValueOnce(refresh.promise);
    s.spies.pollPairing.mockRejectedValueOnce(offline.error).mockReturnValueOnce(approval.promise);
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      await s.start();
      await act(async () => { fireEvent.click(screen.getByText('立即检查状态')); });
      expect(s.spies.shellState).toHaveBeenCalledTimes(2);
      act(() => { vi.advanceTimersByTime(60_000); });
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(2);
      await act(async () => { refresh.resolve(result === 'pending' ? { ...s.waiting, daemonVersion: 'updated' } : s.snapshot('1')); });
      if (result === 'pending') expect(screen.getByText(/updated/)).toBeInTheDocument();
      expect(screen.getByText('等待目标电脑确认')).toBeInTheDocument();
      expect(s.open.mock.calls.map(call => call[1])).toEqual(['1']);
      await act(async () => { approval.resolve(s.confirmed); });
      await s.verifyLive('3', s.active(), s.confirmed.targetHost);
      expect(s.open.mock.calls.map(call => call[1])).toEqual(['1', '3']);
    } finally { vi.useRealTimers(); }
  });

  it.each(['pending', 'error'])('A2 ignores a failed poll refresh after a newer pending result (%s)', async result => {
    const s = await phonePairingPage(false);
    const read = heldState();
    s.spies.startPairing.mockResolvedValueOnce(s.waiting);
    await s.start();
    s.spies.shellState.mockReturnValueOnce(read.promise);
    s.spies.pollPairing.mockRejectedValueOnce(offline.error)
      .mockResolvedValueOnce({ ...s.waiting, daemonVersion: 'new-version' }).mockResolvedValueOnce(s.confirmed);
    const check = () => act(async () => { fireEvent.click(screen.getByRole('button', { name: '立即检查状态' })); });
    await check();
    expect(screen.getByRole('alert')).toHaveTextContent('offline');
    expect(s.spies.shellState).toHaveBeenCalledTimes(2);
    await check();
    expect(screen.getByText(/new-version/)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
    await act(async () => {
      if (result === 'error') read.reject(offline.error);
      else read.resolve({ ...s.waiting, daemonVersion: 'old-version' });
    });
    expect(screen.getByText(/new-version/)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(s.open).toHaveBeenCalledTimes(s.baseline);
    await check();
    expect(s.spies.pollPairing).toHaveBeenCalledTimes(3);
    await s.verifyLive('3', s.active(), s.confirmed.targetHost);
    expect(s.open.mock.calls.slice(s.baseline).map(call => call[1])).toEqual(['3']);
  });

  it('A2 keeps the only approval in flight across a refreshed deadline', async () => {
    const s = await phonePairingPage(false);
    const read = heldState();
    const approval = heldState();
    s.spies.startPairing.mockResolvedValueOnce(s.waiting);
    s.spies.shellState.mockReturnValueOnce(read.promise);
    s.spies.pollPairing.mockRejectedValueOnce(offline.error).mockReturnValueOnce(approval.promise);
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      await s.start();
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '立即检查状态' })); });
      expect(s.spies.shellState).toHaveBeenCalledTimes(2);
      act(() => { vi.advanceTimersByTime(60_000); });
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(2);
      await act(async () => { read.resolve({ ...s.waiting, expiresAtMs: s.waiting.expiresAtMs + 1000 }); });
      expect(screen.getByText('等待目标电脑确认')).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: '立即检查状态' }));
      act(() => { vi.advanceTimersByTime(60_000); });
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(2);
      expect(s.open).toHaveBeenCalledTimes(s.baseline);
      await act(async () => { approval.resolve(s.confirmed); });
      await s.verifyLive('3', s.active(), s.confirmed.targetHost);
      expect(s.open.mock.calls.slice(s.baseline).map(call => call[1])).toEqual(['3']);
    } finally { vi.useRealTimers(); }
  });

  it.each(['reject', 'cached', 'pending'])('A2 retries the real rescan button after a failed exit (%s)', async result => {
    const s = await phonePairingPage(false);
    const late = heldState();
    s.spies.startPairing.mockResolvedValueOnce(s.waiting);
    s.spies.pollPairing.mockReturnValueOnce(late.promise);
    await s.start();
    fireEvent.click(screen.getByRole('button', { name: '立即检查状态' }));
    expect(s.spies.pollPairing).toHaveBeenCalledTimes(1);
    if (result === 'reject') s.spies.disconnectHost.mockRejectedValueOnce(offline.error);
    else s.spies.disconnectHost.mockResolvedValueOnce(result === 'cached' ? s.confirmed : s.waiting);
    s.spies.disconnectHost.mockResolvedValueOnce(empty);
    const rescan = () => act(async () => { fireEvent.click(screen.getByRole('button', { name: '重新扫码' })); });
    await rescan();
    expect(screen.getByRole('alert')).toHaveTextContent(result === 'reject' ? 'offline' : '未能结束等待');
    expect(screen.getByRole('button', { name: '重新扫码' })).toBeEnabled();
    await act(async () => { late.resolve(s.confirmed); });
    expect(screen.getByText('等待目标电脑确认')).toBeInTheDocument();
    await rescan();
    expect(s.spies.disconnectHost).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('button', { name: '扫码配对' })).toBeEnabled();
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(s.open).toHaveBeenCalledTimes(s.baseline);
  });

  const manualCheck = () => fireEvent.click(screen.getByRole('button', { name: '立即检查状态' }));
  const rejectedPairing = { code: 'PREVIEW_EXPIRED', data: { reason: 'pairing-rejected' },
    message: 'invalidated', dispatch: 'dispatched' } as const;

  it.each(['slow', 'failed', 'expired', 'unauthorized'])('A2 stops a terminal phone check before another tick or click (%s)', async order => {
    const s = await phonePairingPage(false);
    const poll = heldState();
    const read = heldState();
    const error = order === 'unauthorized' ? revoked : order === 'expired' ? { ...rejectedPairing, data: undefined } : rejectedPairing;
    const reason = order === 'unauthorized' ? 'revoked' : order === 'expired' ? '配对码已失效' : '电脑拒绝了配对';
    s.spies.startPairing.mockResolvedValueOnce(s.waiting);
    s.spies.pollPairing.mockReturnValueOnce(poll.promise).mockRejectedValue({ ...missingPair, code: 'INVALID_ARGUMENT' });
    s.spies.shellState.mockReturnValueOnce(read.promise);
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      await s.start();
      await act(async () => {
        vi.advanceTimersByTime(60_000);
        expect(s.spies.pollPairing).toHaveBeenCalledTimes(1);
        poll.reject(error);
        await poll.promise.catch(() => {});
        await Promise.resolve();
        const old = screen.queryByRole('button', { name: '立即检查状态' });
        if (old) {
          expect(old).toBeEnabled();
          fireEvent.click(old);
        }
        vi.advanceTimersByTime(60_000);
      });
      expect(screen.queryByText('等待目标电脑确认')).toBeNull();
      expect(screen.getByRole('alert')).toHaveTextContent(reason);
      await act(async () => {
        if (order === 'failed') {
          void read.promise.catch(() => {});
          read.reject(offline.error);
        } else read.resolve(s.waiting);
        await vi.advanceTimersByTimeAsync(120_000);
      });
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(1);
      expect(s.spies.shellState).toHaveBeenCalledTimes(1);
      expect(screen.getByRole('alert')).toHaveTextContent(reason);
      expect(screen.queryByRole('button', { name: '立即检查状态' })).toBeNull();
      expect(screen.getByRole('button', { name: '扫码配对' })).toBeEnabled();
      expect(s.open).toHaveBeenCalledTimes(s.baseline);
    } finally { vi.useRealTimers(); }
    s.spies.startPairing.mockClear().mockResolvedValueOnce(s.waiting);
    await s.start('scan');
    expect(screen.getByText('等待目标电脑确认')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it.each(['pending', 'failed'])('A2 keeps rejection ahead of an outstanding transient refresh (%s)', async order => {
    const s = await phonePairingPage(false);
    const read = heldState();
    s.spies.startPairing.mockResolvedValueOnce(s.waiting);
    s.spies.shellState.mockReturnValueOnce(read.promise);
    s.spies.pollPairing.mockRejectedValueOnce(offline.error).mockRejectedValueOnce(rejectedPairing);
    await s.start();
    await act(async () => { manualCheck(); });
    expect(s.spies.shellState).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('alert')).toHaveTextContent('offline');
    await act(async () => { manualCheck(); });
    expect(screen.getByRole('alert')).toHaveTextContent('电脑拒绝了配对');
    await act(async () => {
      if (order === 'failed') read.reject(offline.error);
      else read.resolve({ ...s.waiting, expiresAtMs: s.waiting.expiresAtMs + 1000 });
    });
    expect(screen.getByRole('alert')).toHaveTextContent('电脑拒绝了配对');
    expect(s.spies.pollPairing).toHaveBeenCalledTimes(2);
    expect(s.spies.shellState).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('button', { name: '扫码配对' })).toBeEnabled();
  });

  it('A2 accepts the only approval started by the old timer before deadline layout commits', async () => {
    const s = await phonePairingPage(false);
    const read = heldState();
    const approval = heldState();
    const expiresAtMs = s.waiting.expiresAtMs + 4000;
    s.spies.startPairing.mockResolvedValueOnce(s.waiting);
    s.spies.shellState.mockReturnValueOnce(read.promise);
    s.spies.pollPairing.mockRejectedValueOnce(offline.error).mockReturnValueOnce(approval.promise);
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      await s.start();
      await act(async () => { manualCheck(); });
      expect(s.spies.shellState).toHaveBeenCalledTimes(2);
      await act(async () => {
        read.resolve({ ...s.waiting, expiresAtMs });
        await read.promise;
        expect(screen.getByText(/截止时间戳/)).toHaveTextContent(String(s.waiting.expiresAtMs));
        vi.advanceTimersByTime(60_000);
        expect(s.spies.pollPairing).toHaveBeenCalledTimes(2);
      });
      expect(screen.getByText(/截止时间戳/)).toHaveTextContent(String(expiresAtMs));
      manualCheck();
      expect(screen.getByRole('button', { name: '立即检查状态' })).toBeDisabled();
      act(() => { vi.advanceTimersByTime(60_000); });
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(2);
      await act(async () => { approval.resolve(s.confirmed); });
      await s.verifyLive('3', s.active(), s.confirmed.targetHost);
      expect(s.open.mock.calls.slice(s.baseline).map(call => call[1])).toEqual(['3']);
    } finally { vi.useRealTimers(); }
  });

  it.each(['manual', 'tick'])('A2 keeps the updated deadline across another timeout and a third check (%s)', async trigger => {
    const s = await phonePairingPage(false);
    const first = heldState();
    const second = heldState();
    const retry = heldState();
    const approval = heldState();
    const expiresAtMs = s.waiting.expiresAtMs + 3000;
    s.spies.startPairing.mockResolvedValueOnce(s.waiting);
    s.spies.shellState.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    s.spies.pollPairing.mockRejectedValueOnce(offline.error).mockReturnValueOnce(retry.promise).mockReturnValueOnce(approval.promise);
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      await s.start();
      await act(async () => { manualCheck(); });
      manualCheck();
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(2);
      await act(async () => {
        first.resolve({ ...s.waiting, expiresAtMs });
        await first.promise;
        retry.reject(offline.error);
        await retry.promise.catch(() => {});
        if (trigger === 'tick') vi.advanceTimersByTime(60_000);
      });
      expect(s.spies.shellState).toHaveBeenCalledTimes(3);
      expect(screen.getByText(/截止时间戳/)).toHaveTextContent(String(expiresAtMs));
      if (trigger === 'manual') {
        expect(screen.getByRole('button', { name: '立即检查状态' })).toBeEnabled();
        manualCheck();
      }
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(3);
      act(() => { vi.advanceTimersByTime(60_000); });
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(3);
      await act(async () => { approval.resolve(s.confirmed); });
      const live = await s.verifyLive('3', s.active(), s.confirmed.targetHost);
      await act(async () => { second.resolve(s.waiting); });
      await s.verifyLive('3', live, s.confirmed.targetHost);
      expect(s.open.mock.calls.slice(s.baseline).map(call => call[1])).toEqual(['3']);
    } finally { vi.useRealTimers(); }
  });

  it('A2 stops at a shortened deadline and never copies it into the next scan', async () => {
    const s = await phonePairingPage(false);
    const read = heldState();
    const { clock } = s;
    const start = s.waiting.expiresAtMs - 60_000;
    const expiresAtMs = start + 800;
    s.spies.startPairing.mockResolvedValue(s.waiting);
    s.spies.shellState.mockReturnValueOnce(read.promise);
    s.spies.pollPairing.mockRejectedValueOnce(offline.error);
    s.spies.disconnectHost.mockResolvedValueOnce(empty);
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'setTimeout', 'clearTimeout'] });
    try {
      clock.mockReturnValue(start);
      await s.start();
      await act(async () => { manualCheck(); });
      await act(async () => { read.resolve({ ...s.waiting, expiresAtMs }); });
      expect(screen.getByText(/截止时间戳/)).toHaveTextContent(String(expiresAtMs));
      clock.mockReturnValue(expiresAtMs - 1);
      act(() => { vi.advanceTimersByTime(799); });
      expect(screen.getByRole('button', { name: '立即检查状态' })).toBeEnabled();
      clock.mockReturnValue(expiresAtMs);
      act(() => { vi.advanceTimersByTime(1); });
      expect(screen.getByRole('alert')).toHaveTextContent('配对码已过期');
      expect(screen.queryByRole('button', { name: '立即检查状态' })).toBeNull();
      act(() => { vi.advanceTimersByTime(60_000); });
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(1);
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重新扫码' })); });
      expect(screen.getByRole('button', { name: '扫码配对' })).toBeEnabled();
    } finally { vi.useRealTimers(); }
    s.spies.startPairing.mockClear();
    await s.start('scan');
    expect(screen.getByText(/截止时间戳/)).toHaveTextContent(String(s.waiting.expiresAtMs));
    expect(screen.getByRole('button', { name: '立即检查状态' })).toBeEnabled();
  });

  it('A2 discards a delayed deadline and approval across a new scan for the same target', async () => {
    const s = await phonePairingPage(false);
    const read = heldState();
    const old = heldState();
    s.spies.startPairing.mockResolvedValue(s.waiting);
    s.spies.shellState.mockReturnValueOnce(read.promise);
    s.spies.pollPairing.mockRejectedValueOnce(offline.error).mockReturnValueOnce(old.promise).mockResolvedValueOnce(s.confirmed);
    s.spies.disconnectHost.mockResolvedValueOnce(empty);
    await s.start();
    await act(async () => { manualCheck(); });
    expect(s.spies.shellState).toHaveBeenCalledTimes(2);
    manualCheck();
    expect(s.spies.pollPairing).toHaveBeenCalledTimes(2);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重新扫码' })); });
    s.spies.startPairing.mockClear();
    await s.start('scan');
    await act(async () => {
      read.resolve({ ...s.waiting, expiresAtMs: Date.now() - 1 });
      old.resolve(s.confirmed);
    });
    expect(screen.getByText(/截止时间戳/)).toHaveTextContent(String(s.waiting.expiresAtMs));
    expect(s.open).toHaveBeenCalledTimes(s.baseline);
    await act(async () => { manualCheck(); });
    expect(s.spies.pollPairing).toHaveBeenCalledTimes(3);
    await s.verifyLive('3', s.active(), s.confirmed.targetHost);
  });

  it('A2 blocks duplicate checks until an abandoned poll settles after failed rescan', async () => {
    const s = await phonePairingPage(false);
    const old = heldState();
    s.spies.startPairing.mockResolvedValueOnce(s.waiting);
    s.spies.disconnectHost.mockRejectedValueOnce(offline.error);
    s.spies.pollPairing.mockReturnValueOnce(old.promise).mockResolvedValueOnce(s.confirmed);
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      await s.start();
      manualCheck();
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重新扫码' })); });
      expect(screen.getByRole('button', { name: '重新扫码' })).toBeEnabled();
      const button = screen.getByRole('button', { name: '立即检查状态' });
      if (!button.hasAttribute('disabled')) fireEvent.click(button);
      act(() => { vi.advanceTimersByTime(120_000); });
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(1);
      await act(async () => { old.resolve(s.confirmed); });
      expect(screen.getByText('等待目标电脑确认')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: '立即检查状态' })).toBeEnabled();
      await act(async () => { manualCheck(); });
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(2);
      await s.verifyLive('3', s.active(), s.confirmed.targetHost);
    } finally { vi.useRealTimers(); }
  });

  it.each(['approval-first', 'exit-first'])('A2 refuses a cached abandoned approval after failed rescan (%s)', async order => {
    const s = await phonePairingPage(false);
    const poll = heldState();
    const exit = heldState();
    const next = { ...s.confirmed, descriptor: s.snapshot('4').descriptor };
    s.spies.startPairing.mockResolvedValue(s.waiting);
    s.spies.disconnectHost.mockReturnValueOnce(exit.promise).mockResolvedValueOnce(empty);
    s.spies.pollPairing.mockImplementationOnce(async () => {
      const approved = await poll.promise;
      s.setState(approved);
      return approved;
    }).mockRejectedValueOnce({ ...missingPair, code: 'INVALID_ARGUMENT', message: 'no pending pairing request' })
      .mockResolvedValueOnce(next);
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      await s.start();
      manualCheck();
      fireEvent.click(screen.getByRole('button', { name: '重新扫码' }));
      expect(s.spies.disconnectHost).toHaveBeenCalledTimes(1);
      const approve = () => act(async () => { poll.resolve(s.confirmed); });
      const failExit = () => act(async () => { exit.reject(offline.error); });
      if (order === 'approval-first') { await approve(); await failExit(); }
      else { await failExit(); await approve(); }
      expect(screen.getByText('等待目标电脑确认')).toBeInTheDocument();
      expect(s.spies.shellState).toHaveBeenCalledTimes(1);
      await act(async () => { vi.advanceTimersByTime(60_000); });
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(2);
      expect(s.spies.shellState).toHaveBeenCalledTimes(2);
      await expect(s.spies.shellState.mock.results[1].value).resolves.toBe(s.confirmed);
      expect(screen.getByText('等待目标电脑确认')).toBeInTheDocument();
      expect(screen.queryByTestId('remote-session')).toBeNull();
      expect(s.open).toHaveBeenCalledTimes(s.baseline);
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重新扫码' })); });
      expect(s.spies.disconnectHost).toHaveBeenCalledTimes(2);
      expect(screen.getByRole('button', { name: '扫码配对' })).toBeEnabled();
    } finally { vi.useRealTimers(); }
    s.spies.startPairing.mockClear();
    await s.start('scan');
    expect(s.open).toHaveBeenCalledTimes(s.baseline);
    await act(async () => { manualCheck(); });
    expect(s.spies.pollPairing).toHaveBeenCalledTimes(3);
    await s.verifyLive('4', s.active(), next.targetHost);
    expect(s.open.mock.calls.slice(s.baseline).map(call => call[1])).toEqual(['4']);
  });

  it.each(['exit-rejected', 'exit-unauthorized', 'poll-rejected', 'poll-unauthorized'])('A2 ends a live round on terminal failure across a failed exit (%s)', async order => {
    const s = await phonePairingPage(false);
    const poll = heldState();
    const exit = heldState();
    const exitFirst = order.startsWith('exit-');
    const unauthorized = order.endsWith('unauthorized');
    const reason = unauthorized ? 'revoked' : '电脑拒绝了配对';
    s.spies.startPairing.mockResolvedValue(s.waiting);
    s.spies.pollPairing.mockReturnValueOnce(poll.promise).mockRejectedValue({ ...missingPair, code: 'INVALID_ARGUMENT' });
    s.spies.disconnectHost.mockReturnValueOnce(exit.promise);
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      await s.start();
      act(() => { vi.advanceTimersByTime(60_000); });
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(1);
      const old = screen.getByRole('button', { name: '立即检查状态' });
      fireEvent.click(screen.getByRole('button', { name: '重新扫码' }));
      expect(s.spies.disconnectHost).toHaveBeenCalledTimes(1);
      if (exitFirst) {
        await act(async () => { exit.reject(offline.error); });
        expect(old).toBeEnabled();
      }
      await act(async () => {
        poll.reject(unauthorized ? revoked : rejectedPairing);
        await poll.promise.catch(() => {});
        fireEvent.click(old);
        vi.advanceTimersByTime(60_000);
      });
      if (!exitFirst) await act(async () => { exit.reject(offline.error); });
      act(() => { vi.advanceTimersByTime(120_000); });
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(1);
      expect(s.spies.shellState).toHaveBeenCalledTimes(1);
      expect(screen.queryByText('等待目标电脑确认')).toBeNull();
      expect(screen.getByRole('alert')).toHaveTextContent(reason);
      expect(screen.getByRole('button', { name: '扫码配对' })).toBeEnabled();
      expect(s.open).toHaveBeenCalledTimes(s.baseline);
    } finally { vi.useRealTimers(); }
    s.spies.startPairing.mockClear();
    await s.start('scan');
    expect(screen.getByText('等待目标电脑确认')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it.each(['rejected', 'expired', 'unauthorized'])('A2 shows a terminal refresh before the later poll rejection (%s)', async kind => {
    const s = await phonePairingPage(false);
    const read = heldState();
    const poll = heldState();
    const lastError = kind === 'unauthorized' ? revoked : kind === 'expired' ? { ...rejectedPairing, data: undefined } : rejectedPairing;
    const reason = kind === 'unauthorized' ? 'revoked' : kind === 'expired' ? '配对码已失效' : '电脑拒绝了配对';
    s.spies.startPairing.mockResolvedValueOnce(s.waiting);
    s.spies.shellState.mockReturnValueOnce(read.promise);
    s.spies.pollPairing.mockRejectedValueOnce(offline.error).mockReturnValueOnce(poll.promise);
    await s.start();
    await act(async () => { manualCheck(); });
    expect(screen.getByRole('alert')).toHaveTextContent('offline');
    manualCheck();
    expect(s.spies.pollPairing).toHaveBeenCalledTimes(2);
    await act(async () => { read.resolve({ ...empty, hosts: s.waiting.hosts, lastError }); });
    expect(screen.getByRole('alert')).toHaveTextContent(reason);
    expect(screen.getByRole('button', { name: '扫码配对' })).toBeEnabled();
    await act(async () => { poll.reject(kind === 'rejected' ? revoked : rejectedPairing); });
    expect(screen.getByRole('alert')).toHaveTextContent(reason);
    expect(screen.queryByText('等待目标电脑确认')).toBeNull();
    expect(s.spies.shellState).toHaveBeenCalledTimes(2);
    expect(s.open).toHaveBeenCalledTimes(s.baseline);
  });

  it.each(['exit', 'new-round'])('A2 ignores a terminal poll after successful rescan (%s)', async when => {
    const s = await phonePairingPage(false);
    const poll = heldState();
    s.spies.startPairing.mockResolvedValue(s.waiting);
    s.spies.pollPairing.mockReturnValueOnce(poll.promise).mockResolvedValueOnce(s.confirmed);
    s.spies.disconnectHost.mockResolvedValueOnce(empty);
    await s.start();
    manualCheck();
    expect(s.spies.pollPairing).toHaveBeenCalledTimes(1);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重新扫码' })); });
    if (when === 'exit') await act(async () => { poll.reject(rejectedPairing); });
    expect(screen.getByRole('button', { name: '扫码配对' })).toBeEnabled();
    expect(screen.queryByRole('alert')).toBeNull();
    s.spies.startPairing.mockClear();
    await s.start('scan');
    if (when === 'new-round') await act(async () => { poll.reject(revoked); });
    expect(screen.getByText('等待目标电脑确认')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(s.spies.shellState).toHaveBeenCalledTimes(1);
    await act(async () => { manualCheck(); });
    await s.verifyLive('3', s.active(), s.confirmed.targetHost);
  });

  it.each(['extended', 'shortened'])('A2 checks the accepted deadline between two cutoffs before layout (%s)', async change => {
    const s = await phonePairingPage(false);
    const read = heldState();
    const poll = heldState();
    const extended = change === 'extended';
    const prior = s.waiting.expiresAtMs;
    const expiresAtMs = prior + (extended ? 4000 : -4000);
    s.spies.startPairing.mockResolvedValueOnce(s.waiting);
    s.spies.shellState.mockReturnValueOnce(read.promise);
    s.spies.pollPairing.mockRejectedValueOnce(offline.error).mockReturnValueOnce(poll.promise);
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      await s.start();
      await act(async () => { manualCheck(); });
      expect(s.spies.shellState).toHaveBeenCalledTimes(2);
      await act(async () => {
        read.resolve({ ...s.waiting, expiresAtMs });
        await read.promise;
        s.clock.mockReturnValue((prior + expiresAtMs) / 2);
        expect(screen.getByText(/截止时间戳/)).toHaveTextContent(String(prior));
        vi.advanceTimersByTime(60_000);
        expect(s.spies.pollPairing).toHaveBeenCalledTimes(extended ? 2 : 1);
      });
      expect(screen.getByText(/截止时间戳/)).toHaveTextContent(String(expiresAtMs));
      if (extended) {
        await act(async () => { poll.resolve(s.confirmed); });
        await s.verifyLive('3', s.active(), s.confirmed.targetHost);
      } else {
        expect(screen.getByRole('alert')).toHaveTextContent('配对码已过期');
        expect(screen.queryByRole('button', { name: '立即检查状态' })).toBeNull();
        act(() => { vi.advanceTimersByTime(60_000); });
        expect(s.spies.pollPairing).toHaveBeenCalledTimes(1);
        expect(s.open).toHaveBeenCalledTimes(s.baseline);
      }
    } finally { vi.useRealTimers(); }
  });

  it.each(['timeout', 'terminal', 'exit-success', 'exit-failure'])('A2 releases phone wait timers and ignores late results on unmount (%s)', async result => {
    const s = await phonePairingPage(false);
    const poll = heldState();
    const exit = heldState();
    const exiting = result.startsWith('exit-');
    s.spies.startPairing.mockResolvedValueOnce(s.waiting);
    s.spies.pollPairing.mockReturnValueOnce(poll.promise);
    s.spies.disconnectHost.mockReturnValueOnce(exit.promise);
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'setTimeout', 'clearTimeout'] });
    try {
      await s.start();
      manualCheck();
      if (exiting) fireEvent.click(screen.getByRole('button', { name: '重新扫码' }));
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(1);
      expect(s.spies.disconnectHost).toHaveBeenCalledTimes(exiting ? 1 : 0);
      expect(vi.getTimerCount()).toBeGreaterThan(0);
      s.unmount();
      expect(vi.getTimerCount()).toBe(0);
      await act(async () => {
        if (result === 'exit-success') exit.resolve(empty);
        if (result === 'exit-failure') exit.reject(offline.error);
        if (exiting) poll.resolve(s.confirmed);
        else poll.reject(result === 'timeout' ? offline.error : rejectedPairing);
      });
      expect(vi.getTimerCount()).toBe(0);
      act(() => { vi.advanceTimersByTime(120_000); });
      expect(s.spies.shellState).toHaveBeenCalledTimes(1);
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(1);
      expect(s.open).toHaveBeenCalledTimes(s.baseline);
    } finally { vi.useRealTimers(); }
  });

  it('A2 keeps the latest pending details after an immediate failed-poll refresh', async () => {
    const s = await phonePairingPage(false);
    s.spies.startPairing.mockResolvedValueOnce(s.waiting);
    await s.start();
    s.spies.pollPairing.mockRejectedValueOnce(offline.error).mockResolvedValueOnce(s.confirmed);
    s.spies.shellState.mockResolvedValueOnce({ ...s.waiting, daemonVersion: 'refreshed' });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '立即检查状态' })); });
    expect(s.spies.shellState).toHaveBeenCalledTimes(2);
    expect(screen.getByText(/refreshed/)).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('offline');
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '立即检查状态' })); });
    expect(s.spies.pollPairing).toHaveBeenCalledTimes(2);
    await s.verifyLive('3', s.active(), s.confirmed.targetHost);
    expect(s.open.mock.calls.slice(s.baseline).map(call => call[1])).toEqual(['3']);
  });

  it('A2 keeps phone confirmation scoped to the current round even for the same target', async () => {
    const s = await phonePairingPage();
    const old = heldState();
    const current = heldState();
    s.spies.startPairing.mockResolvedValue(s.waiting);
    s.spies.pollPairing.mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise);
    await s.start();
    fireEvent.click(screen.getByText('立即检查状态'));
    expect(s.spies.pollPairing).toHaveBeenCalledTimes(1);
    s.spies.disconnectHost.mockResolvedValueOnce(offline);
    await act(async () => { s.actions.disconnect(); });
    expect(screen.getByRole('button', { name: '扫码配对' })).toBeEnabled();
    s.spies.startPairing.mockClear();
    await s.start();
    fireEvent.click(screen.getByText('立即检查状态'));
    expect(s.spies.pollPairing).toHaveBeenCalledTimes(2);
    await act(async () => { old.resolve(s.confirmed); });
    expect(screen.getByRole('button', { name: '立即检查状态' })).toBeDisabled();
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1']);
    await act(async () => { current.resolve({ ...s.confirmed, descriptor: s.snapshot('4').descriptor }); });
    await s.verifyLive('4', s.active(), s.confirmed.targetHost);
  });

  it('A2 does not start phone pairing after a delayed scan import outlives its mount', async () => {
    const s = await phonePairingPage();
    const intro = heldState();
    s.spies.importIntro.mockReturnValueOnce(intro.promise);
    await scanPhoneLink();
    expect(s.spies.importIntro).toHaveBeenCalledTimes(1);
    expect(s.spies.startPairing).not.toHaveBeenCalled();
    s.unmount();
    await act(async () => { intro.resolve({ ...s.snapshot('1'), hosts: s.waiting.hosts }); });
    expect(s.spies.startPairing).not.toHaveBeenCalled();
    expect(s.spies.pollPairing).not.toHaveBeenCalled();
  });

  it.each(['manual', 'scan'])('A2 discards a late %s pairing after switching phone targets', async path => {
    const s = await phonePairingPage();
    const pairing = heldState();
    s.spies.startPairing.mockReturnValueOnce(pairing.promise);
    await s.start(path);
    s.spies.switchHost.mockResolvedValueOnce({ ...s.snapshot('4'), targetHost: other, hosts: [{ ...host, targetHost: other }] });
    await act(async () => { s.actions.switchTo(other); });
    const current = await s.verifyLive('4', s.active(), other);
    await act(async () => { pairing.resolve(s.waiting); });
    await s.verifyLive('4', current, other);
    expect(screen.queryByText('等待目标电脑确认')).toBeNull();
  });

  it.each(['manual', 'scan'])('A2 discards a late %s pairing after phone disconnect', async path => {
    const s = await phonePairingPage();
    const pairing = heldState();
    s.spies.startPairing.mockReturnValueOnce(pairing.promise);
    await s.start(path);
    s.spies.disconnectHost.mockResolvedValueOnce(offline);
    await act(async () => { s.actions.disconnect(); });
    expect(s.spies.disconnectHost).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: '扫码配对' })).toBeEnabled();
    await act(async () => { pairing.resolve(s.waiting); });
    expect(screen.getByRole('button', { name: '扫码配对' })).toBeEnabled();
    expect(screen.queryByText('等待目标电脑确认')).toBeNull();
    expect(screen.queryByText('返回当前会话')).toBeNull();
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1']);
  });

  it.each(['import', 'manual', 'scan'])('A2 ignores a stale phone %s error and keeps the newer action busy', async path => {
    const s = await phonePairingPage();
    const stale = heldState();
    const disconnect = heldState();
    if (path === 'import') {
      s.spies.importIntro.mockReturnValueOnce(stale.promise);
      fireEvent.change(screen.getByLabelText('引介码 JSON'), { target: { value: example.introCode } });
      fireEvent.click(screen.getByText('导入引介码'));
      expect(s.spies.importIntro).toHaveBeenCalledTimes(1);
    } else {
      s.spies.startPairing.mockReturnValueOnce(stale.promise);
      await s.start(path);
    }
    s.spies.disconnectHost.mockReturnValueOnce(disconnect.promise);
    act(() => { s.actions.disconnect(); });
    expect(s.spies.disconnectHost).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: '扫码配对' })).toBeDisabled();
    await act(async () => { stale.reject(offline.error); });
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByRole('button', { name: '扫码配对' })).toBeDisabled();
    await act(async () => { disconnect.resolve(offline); });
    expect(screen.getByRole('button', { name: '扫码配对' })).toBeEnabled();
  });

  async function retiringPhone(revoke = false) {
    vi.spyOn(Date, 'now').mockReturnValue(example.expiresAtMs - 60_000);
    const s = await catalogShell(false, { available: () => true, start: async () => () => {}, readFrame: () => example.pairingLink });
    const request = heldState();
    const refresh = heldState();
    s.spies.invoke.mockReturnValueOnce(request.promise);
    s.spies.shellState.mockReturnValueOnce(refresh.promise);
    const read = s.old.connection.client.daemon.status({});
    expect(s.spies.invoke).toHaveBeenLastCalledWith(host.targetHost, '1', 'daemon.status', {});
    act(() => { s.old.capabilities.hostLink!.addComputer(); });
    expect(screen.getByText('返回当前会话')).toBeInTheDocument();
    const baseline = await managementBaseline(s);
    const error = revoke ? revoked : { ...missingPair, code: 'BACKEND_CONNECTION_RETIRED' };
    await act(async () => {
      request.reject(error);
      await expect(read).rejects.toMatchObject({ code: error.code });
    });
    expect(s.spies.shellState).toHaveBeenCalledTimes(2);
    expect(s.open.mock.calls.slice(baseline)).toEqual([]);
    return { ...s, refresh, baseline };
  }

  it.each(['manual', 'scan'])('A2 consumes the retired phone snapshot during a %s import', async path => {
    const scan = path === 'scan';
    const s = await retiringPhone(scan);
    const intro = heldState();
    s.spies.importIntro.mockReturnValueOnce(intro.promise);
    if (scan) await scanPhoneLink();
    else {
      fireEvent.change(screen.getByLabelText('引介码 JSON'), { target: { value: example.introCode } });
      fireEvent.click(screen.getByText('导入引介码'));
    }
    expect(s.spies.importIntro).toHaveBeenCalledTimes(1);
    expect(s.spies.startPairing).not.toHaveBeenCalled();
    await act(async () => {
      s.refresh.resolve(scan ? { ...imported, notice: 'permission removed' }
        : { ...offline, hosts: [{ ...host, active: false, label: 'Offline PC' }] });
    });
    expect(screen.queryByText('返回当前会话')).toBeNull();
    expect(screen.getByText(scan ? 'permission removed' : 'Offline PC')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '扫码配对' })).toBeDisabled();
    s.spies.startPairing.mockResolvedValueOnce(pending);
    await act(async () => { intro.resolve(s.snapshot('1')); });
    expect(screen.queryByText('返回当前会话')).toBeNull();
    expect(screen.queryByTestId('remote-session')).toBeNull();
    if (scan) {
      expect(s.spies.startPairing).toHaveBeenCalledExactlyOnceWith(host.targetHost, example.pairingCode, expect.any(String));
      s.spies.pollPairing.mockResolvedValueOnce(s.snapshot('2'));
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '立即检查状态' })); });
    } else {
      s.spies.connectHost.mockResolvedValueOnce(s.snapshot('2'));
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '连接' })); });
      expect(s.spies.connectHost).toHaveBeenCalledExactlyOnceWith(host.targetHost);
    }
    await s.verifyLive('2');
    expect(s.open.mock.calls.slice(s.baseline).map(call => call[1])).toEqual(['2']);
  });

  it.each(['cached', 'pending', 'switch', 'disconnect'])('A2 fences the retired phone status read on %s', async path => {
    const s = await retiringPhone();
    const link = s.old.capabilities.hostLink!;
    if (path === 'pending') {
      s.spies.startPairing.mockResolvedValueOnce(pending);
      await scanPhoneLink();
      expect(screen.getByText('等待目标电脑确认')).toBeInTheDocument();
    } else if (path === 'switch') {
      s.spies.switchHost.mockResolvedValueOnce({ ...s.snapshot('4'), targetHost: other, hosts: [{ ...host, targetHost: other }] });
      await act(async () => { link.switchTo(other); });
      await s.verifyLive('4', s.active(), other);
    } else if (path === 'disconnect') {
      s.spies.disconnectHost.mockResolvedValueOnce(offline);
      await act(async () => { link.disconnect(); });
      expect(s.spies.disconnectHost).toHaveBeenCalledTimes(1);
    }
    const current = s.active();
    await act(async () => { s.refresh.resolve(path === 'cached' ? s.snapshot('1') : { ...imported, notice: 'stale retirement' }); });
    expect(screen.queryByText('stale retirement')).toBeNull();
    expect(screen.queryByText('返回当前会话')).toBeNull();
    if (path === 'switch') {
      await s.verifyLive('4', current, other);
      expect(s.open.mock.calls.slice(s.baseline).map(call => call[1])).toEqual(['4']);
      return;
    }
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(s.open.mock.calls.slice(s.baseline)).toEqual([]);
    if (path === 'pending') expect(screen.getByText('等待目标电脑确认')).toBeInTheDocument();
    else expect(screen.getAllByRole('button', { name: '连接' })[0]).toBeEnabled();
  });

  it.each(['reject', 'cached', 'pending'])('A2 can restart phone pairing after a failed pending disconnect (%s)', async result => {
    const s = await phonePairingPage(false);
    const late = heldState();
    s.spies.startPairing.mockResolvedValue(s.waiting);
    s.spies.pollPairing.mockReturnValueOnce(late.promise);
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      await s.start();
      fireEvent.click(screen.getByRole('button', { name: '立即检查状态' }));
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(1);
      if (result === 'reject') s.spies.disconnectHost.mockRejectedValueOnce(offline.error);
      else s.spies.disconnectHost.mockResolvedValueOnce(result === 'cached' ? s.confirmed : s.waiting);
      await act(async () => { s.actions.disconnect(); });
      expect(s.spies.disconnectHost).toHaveBeenCalledTimes(1);
      await act(async () => { late.resolve(s.confirmed); });
      await act(async () => { await vi.advanceTimersByTimeAsync(120_000); });
      expect(screen.queryByText('等待目标电脑确认')).toBeNull();
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(1);
      expect(s.open.mock.calls.slice(s.baseline)).toEqual([]);
      expect(screen.queryByTestId('remote-session')).toBeNull();
      expect(screen.getByRole('button', { name: '扫码配对' })).toBeEnabled();
      s.spies.startPairing.mockClear();
      await s.start();
      s.spies.pollPairing.mockResolvedValueOnce({ ...s.confirmed, descriptor: s.snapshot('4').descriptor });
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '立即检查状态' })); });
      expect(s.spies.pollPairing).toHaveBeenCalledTimes(2);
      await s.verifyLive('4', s.active(), s.confirmed.targetHost);
      expect(s.open.mock.calls.slice(s.baseline).map(call => call[1])).toEqual(['4']);
    } finally { vi.useRealTimers(); }
  });

  it.each(['manual', 'scan'])('A2 rejects a foreign first pending reply to a %s phone request', async path => {
    const s = await phonePairingPage(false);
    s.spies.startPairing.mockResolvedValueOnce({ ...s.waiting, targetHost: other });
    await s.start(path);
    expect(screen.queryByText('等待目标电脑确认')).toBeNull();
    expect(screen.queryByText('返回当前会话')).toBeNull();
    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect(s.spies.pollPairing).not.toHaveBeenCalled();
    expect(s.open.mock.calls.slice(s.baseline)).toEqual([]);
    s.spies.startPairing.mockClear().mockResolvedValueOnce(s.waiting);
    await s.start();
    s.spies.pollPairing.mockResolvedValueOnce(s.confirmed);
    await act(async () => { fireEvent.click(screen.getByText('立即检查状态')); });
    await s.verifyLive('3', s.active(), s.confirmed.targetHost);
    expect(s.open.mock.calls.slice(s.baseline).map(call => call[1])).toEqual(['3']);
  });

  it.each(['foreign', 'matching'])('A2 checks a %s phone status read after a failed poll without catalog recovery', async result => {
    const s = await phonePairingPage(false);
    s.spies.startPairing.mockResolvedValueOnce(s.waiting);
    await s.start();
    s.spies.pollPairing.mockRejectedValueOnce(offline.error).mockResolvedValueOnce(s.confirmed);
    s.spies.shellState.mockResolvedValueOnce(result === 'matching' ? s.confirmed : s.snapshot('2'));
    await act(async () => { fireEvent.click(screen.getByText('立即检查状态')); });
    expect(s.spies.shellState).toHaveBeenCalledTimes(2);
    if (result === 'foreign') {
      expect(screen.getByText('等待目标电脑确认')).toBeInTheDocument();
      expect(s.open.mock.calls.slice(s.baseline)).toEqual([]);
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '立即检查状态' })); });
    }
    await s.verifyLive('3', s.active(), s.confirmed.targetHost);
    expect(s.open.mock.calls.slice(s.baseline).map(call => call[1])).toEqual(['3']);
  });

  it.each(['connected', 'disconnected'])('A2 refuses a foreign %s status after a failed phone switch outside recovery', async status => {
    const s = await catalogShell(false);
    s.spies.switchHost.mockRejectedValueOnce(offline.error);
    s.spies.shellState.mockResolvedValueOnce(status === 'connected' ? s.snapshot('2') : offline);
    await act(async () => { s.old.capabilities.hostLink!.switchTo(other); });
    expect(s.spies.switchHost).toHaveBeenCalledExactlyOnceWith(other);
    expect(s.spies.shellState).toHaveBeenCalledTimes(2);
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(s.open).toHaveBeenCalledTimes(1);
    s.spies.connectHost.mockResolvedValueOnce({ ...s.snapshot('4'), targetHost: other, hosts: [{ ...host, targetHost: other }] });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重新连接' })); });
    expect(s.spies.connectHost).toHaveBeenCalledExactlyOnceWith(other);
    await s.verifyLive('4', s.active(), other);
  });

  it.each(['offline', 'error'])('A2 honors the last selected phone target across a held switch refresh (%s)', async result => {
    const s = await catalogShell(false);
    const read = heldState();
    s.spies.switchHost.mockRejectedValueOnce(offline.error);
    s.spies.shellState.mockReturnValueOnce(read.promise);
    s.spies.connectHost.mockResolvedValueOnce(s.snapshot('4'));
    await act(async () => { s.old.capabilities.hostLink!.switchTo(other); });
    expect(s.spies.switchHost).toHaveBeenCalledExactlyOnceWith(other);
    expect(s.spies.shellState).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
    fireEvent.click(screen.getByRole('button', { name: '管理或配对电脑' }));
    const choices = screen.getAllByRole('button', { name: '连接' });
    expect(choices).toHaveLength(2);
    expect(choices[0].closest('li')).toHaveTextContent(host.targetHost);
    expect(choices[0]).toBeEnabled();
    fireEvent.click(choices[0]);
    expect(s.spies.connectHost).not.toHaveBeenCalled();
    await act(async () => {
      if (result === 'error') read.reject(offline.error);
      else read.resolve({ ...offline, targetHost: other, hosts: s.snapshot('1').hosts });
    });
    expect(s.spies.connectHost).toHaveBeenCalledExactlyOnceWith(host.targetHost);
    await s.verifyLive('4');
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1', '4']);
  });

  it('A2 cancels a queued automatic retry on opening management without dropping retirement', async () => {
    const s = await scopedCatalog();
    const read = heldState();
    s.spies.shellState.mockReturnValueOnce(read.promise);
    s.spies.invoke.mockRejectedValueOnce(offline.error);
    await act(async () => { wake(); });
    expect(s.spies.shellState).toHaveBeenCalledTimes(2);
    act(wake);
    expect(s.spies.connectHost).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '管理或配对电脑' }));
    await act(async () => { read.resolve({ ...offline, hosts: [{ ...host, label: 'Refreshed', active: false }] }); });
    expect(s.spies.connectHost).not.toHaveBeenCalled();
    expect(screen.getByText('Refreshed', { selector: 'strong' })).toBeInTheDocument();
    s.spies.connectHost.mockResolvedValueOnce(s.snapshot('4'));
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '连接' })); });
    expect(s.spies.connectHost).toHaveBeenCalledExactlyOnceWith(host.targetHost);
    await s.verifyLive('4');
  });

  it.each(['throw', 'offline'])('A2 shows a failed connection from the phone picker after disconnect (%s)', async kind => {
    const s = await scopedCatalog();
    s.spies.disconnectHost.mockResolvedValueOnce(offline);
    await act(async () => { s.old.capabilities.hostLink!.disconnect(); });
    const error = { ...offline.error, message: 'connection timed out' };
    if (kind === 'throw') s.spies.connectHost.mockRejectedValueOnce(error);
    else s.spies.connectHost.mockResolvedValueOnce({ status: 'disconnected', hosts: offline.hosts, error });
    s.spies.connectHost.mockResolvedValueOnce(s.snapshot('4'));
    const connect = () => act(async () => { fireEvent.click(screen.getByRole('button', { name: '连接' })); });
    await connect();
    expect(screen.getByRole('alert')).toHaveTextContent('connection timed out');
    expect(screen.getByRole('alert')).toHaveTextContent(host.label);
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(s.spies.shellState).toHaveBeenCalledTimes(1);
    await connect();
    expect(s.spies.connectHost.mock.calls).toEqual([[host.targetHost], [host.targetHost]]);
    await s.verifyLive('4');
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1', '4']);
  });

  it('A2 shows the protocol upgrade after disconnect without reviving the cached phone session', async () => {
    vi.spyOn(Date, 'now').mockReturnValue(example.expiresAtMs - 60_000);
    const s = await catalogShell(false, { available: () => true, start: async () => () => {}, readFrame: () => example.pairingLink }, true);
    s.spies.disconnectHost.mockResolvedValueOnce(offline);
    await act(async () => { s.old.capabilities.hostLink!.disconnect(); });
    s.spies.importIntro.mockResolvedValueOnce(s.snapshot('1'));
    s.spies.startPairing.mockRejectedValueOnce({ code: 'PROTOCOL_VERSION_UNSUPPORTED', dispatch: 'not-dispatched',
      message: 'incompatible', versionMismatch: { clientVersion: 1, daemonVersion: 2, upgradeSide: 'mobile' } });
    await scanPhoneLink();
    expect(s.spies.startPairing).toHaveBeenCalledExactlyOnceWith(host.targetHost, expect.any(String), expect.any(String));
    expect(screen.getByRole('heading', { name: '协议主版本不兼容' })).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('请升级手机应用');
    expect(screen.getByText('手机端协议版本：v1')).toBeInTheDocument();
    expect(screen.getByText('目标电脑 daemon 协议版本：v2')).toBeInTheDocument();
    await act(async () => { wake(); });
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(s.spies.shellState).toHaveBeenCalledTimes(1);
    expect(s.spies.connectHost).not.toHaveBeenCalled();
    expect(s.open).toHaveBeenCalledTimes(1);
  });

  it.each(['connect', 'removed', 'renamed'])('A2 replaces B with A inside one picker during a refresh (%s)', async result => {
    const s = await catalogShell(false);
    const read = heldState();
    s.spies.switchHost.mockRejectedValueOnce(offline.error);
    s.spies.shellState.mockReturnValueOnce(read.promise);
    await act(async () => { s.old.capabilities.hostLink!.switchTo(other); });
    fireEvent.click(screen.getByRole('button', { name: '管理或配对电脑' }));
    const [a, b] = screen.getAllByRole('button', { name: '连接' });
    expect(b.closest('li')).toHaveTextContent(other);
    expect(a.closest('li')).toHaveTextContent(host.targetHost);
    expect(b).toBeEnabled();
    fireEvent.click(b);
    expect(a).toBeEnabled();
    fireEvent.click(a);
    expect(s.spies.connectHost).not.toHaveBeenCalled();
    if (result === 'renamed') s.spies.connectHost.mockRejectedValueOnce(offline.error);
    else s.spies.connectHost.mockResolvedValueOnce(s.snapshot('4'));
    const hosts = [{ ...host, label: 'Latest A', paired: result !== 'removed', active: false },
      { ...host, label: 'Second', targetHost: other, active: false }];
    await act(async () => { read.resolve({ ...offline, targetHost: other, hosts }); });
    if (result === 'removed') {
      expect(s.spies.connectHost).not.toHaveBeenCalled();
      expect(screen.getByRole('button', { name: '连接' }).closest('li')).toHaveTextContent(other);
      expect(s.open).toHaveBeenCalledTimes(1);
      return;
    }
    expect(s.spies.connectHost).toHaveBeenCalledExactlyOnceWith(host.targetHost);
    if (result === 'renamed') {
      expect(screen.getByRole('alert')).toHaveTextContent('Latest A');
      expect(screen.getByRole('alert')).toHaveTextContent('offline');
      expect(s.open).toHaveBeenCalledTimes(1);
    } else await s.verifyLive('4');
  });

  it.each(['connected', 'disconnected'])('A2 reports an invalid picker reply and lets the phone retry (%s)', async result => {
    const s = await scopedCatalog();
    s.spies.disconnectHost.mockResolvedValueOnce(offline);
    await act(async () => { s.old.capabilities.hostLink!.disconnect(); });
    s.spies.connectHost.mockResolvedValueOnce(result === 'connected'
      ? { ...s.snapshot('2'), hosts: offline.hosts } : { ...offline, targetHost: other })
      .mockResolvedValueOnce(s.snapshot('4'));
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '连接' })); });
    expect(screen.getByRole('alert')).toHaveTextContent(host.label);
    expect(screen.getByRole('alert')).toHaveTextContent('无法核实目标电脑');
    expect(screen.getByRole('button', { name: '连接' })).toBeEnabled();
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(s.open).toHaveBeenCalledTimes(1);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '连接' })); });
    expect(s.spies.connectHost.mock.calls).toEqual([[host.targetHost], [host.targetHost]]);
    await s.verifyLive('4');
    expect(s.open.mock.calls.map(call => call[1])).toEqual(['1', '4']);
  });

  function streamingShell(macRemote: boolean) {
    const snapshot = ready();
    let rejectOpen!: (error: unknown) => void;
    const opened = new Promise<string>((_, reject) => { rejectOpen = reject; });
    const streams = {
      streamOpen: vi.fn(() => opened), streamRead: vi.fn(async () => null), streamClose: vi.fn(async () => {}),
    };
    const shell = mount({ ...snapshot, descriptor: {
      ...snapshot.descriptor, capabilities: ['server-stream'], methods: [...snapshot.descriptor.methods,
        { name: 'daemon.subscribe', callable: true, state: 'available', mutates: false, mode: 'server-stream' }],
    } }, streams, { macRemote });
    return { ...shell, streams, rejectOpen };
  }

  it.each(['invoke', 'stream'])('retires Mac on PAIRING_REQUIRED from %s before a stale status refresh resolves', async path => {
    const stream = path === 'stream' ? streamingShell(true) : undefined;
    const shell = stream ?? mount(ready());
    await screen.findByTestId('remote-session');
    const old = shell.active().connection;
    // Exercise the real transport even on the pre-Mac test head, which has no draft handle yet.
    const store = shell.active().chatDrafts?.store;
    store?.allow([{ peer: address[1], conversationId: address[2] }], []);
    store?.save(address, 'discard this');
    if (store) expect(store.read(address)?.text).toBe('discard this');
    let finish!: (state: MobileShellState) => void;
    shell.spies.shellState.mockClear().mockReturnValueOnce(new Promise<MobileShellState>(resolve => { finish = resolve; }));
    if (stream) {
      await waitFor(() => expect(stream.streams.streamOpen).toHaveBeenCalledExactlyOnceWith(
        host.targetHost, '1', 'daemon.subscribe', expect.anything()));
      await act(async () => { stream.rejectOpen(missingPair); });
      expect(stream.streams.streamRead).not.toHaveBeenCalled();
    } else {
      shell.spies.invoke.mockRejectedValueOnce(missingPair);
      await act(async () => {
        await expect(old.client.daemon.status({})).rejects.toMatchObject({ code: missingPair.code, dispatch: missingPair.dispatch });
      });
    }
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(store).toBeDefined();
    expect(store!.read(address)).toBeUndefined();
    expect(shell.spies.shellState).toHaveBeenCalledTimes(1);
    await expect(old.client.daemon.status({})).rejects.toMatchObject({ code: 'BACKEND_CONNECTION_RETIRED', dispatch: 'not-dispatched' });
    // The controller can still report connected when opening a stream finds no bearer.
    await act(async () => { wake(); finish(ready()); });
    expect(await screen.findByRole('alert')).toHaveTextContent('远程');
    shell.setState(offline);
    await act(async () => { wake(); wake(); });
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(shell.spies.shellState).toHaveBeenCalledTimes(1);
    expect(shell.spies.invoke).toHaveBeenCalledTimes(stream ? 0 : 1);
    expect(shell.spies.connectHost).not.toHaveBeenCalled();
    expect(shell.spies.disconnectHost).not.toHaveBeenCalled();
    expect(shell.spies.startPairing).not.toHaveBeenCalled();
  });

  it('keeps phone PAIRING_REQUIRED refusal semantics for both stream and invoke', async () => {
    const shell = streamingShell(false);
    await screen.findByTestId('remote-session');
    const original = shell.active().connection;
    await waitFor(() => expect(shell.streams.streamOpen).toHaveBeenCalledTimes(1));
    await act(async () => { shell.rejectOpen(missingPair); });
    shell.spies.invoke.mockRejectedValueOnce(missingPair);
    await act(async () => {
      await expect(original.client.daemon.status({})).rejects.toMatchObject({ code: missingPair.code, dispatch: missingPair.dispatch });
    });
    expect(shell.spies.shellState).toHaveBeenCalledTimes(1);
    expect(shell.active().connection).toBe(original);
    expect(screen.getByTestId('remote-session')).toBeInTheDocument();
    await expect(original.client.daemon.status({})).resolves.toBeDefined();
  });

  it.each([
    ['absent descriptor', undefined],
    ['missing methods', { ...makeDescriptor('2'), methods: undefined }],
    ['null method', { ...makeDescriptor('2'), methods: [null] }],
    ['missing write verification', { ...makeDescriptor('2'), verifiedWrites: undefined }],
    ['invalid capabilities', { ...makeDescriptor('2'), capabilities: {} }],
  ] as const)('fails closed on a malformed poll result (%s) without a fallback refresh', async (_, descriptor) => {
    const shell = mount(pending);
    const button = await screen.findByText('立即检查状态');
    shell.setState(ready('3'));
    shell.spies.pollPairing.mockResolvedValueOnce({ ...ready('2'), descriptor });
    await act(async () => { fireEvent.click(button); });
    expect(screen.queryByTestId('remote-session')).toBeNull();
    expect(screen.queryByText('立即检查状态')).toBeNull();
    expect(screen.getByRole('alert')).toHaveTextContent('无法核实远程连接');
    await act(async () => { wake(); });
    expect(shell.spies.shellState).toHaveBeenCalledTimes(1);
    expect(shell.spies.pollPairing).toHaveBeenCalledTimes(1);
    expect(shell.spies.connectHost).not.toHaveBeenCalled();
  });

  it('rejects malformed pending display fields on poll without refreshing the session', async () => {
    for (const fields of [{ installationName: {} }, { daemonVersion: {} }, { expiresAtMs: 'later' }]) {
      const shell = mount(pending);
      const button = await screen.findByText('立即检查状态');
      shell.setState(ready('2'));
      shell.spies.pollPairing.mockResolvedValueOnce({ ...pending, ...fields });
      await act(async () => { fireEvent.click(button); });
      expect(shell.spies.pollPairing).toHaveBeenCalledTimes(1);
      expect(screen.queryByText('立即检查状态')).toBeNull();
      expect(screen.getByRole('alert')).toHaveTextContent('无法核实远程连接');
      await act(async () => { wake(); });
      expect(screen.queryByTestId('remote-session')).toBeNull();
      expect(shell.spies.shellState).toHaveBeenCalledTimes(1);
      expect(shell.spies.connectHost).not.toHaveBeenCalled();
      shell.unmount();
    }
  });

  it('rejects malformed disconnected snapshots on wake before reconnecting or rendering versions', async () => {
    const mismatch = { clientVersion: 1, daemonVersion: 2, upgradeSide: 'mobile' };
    for (const fields of [
      { error: { ...offline.error, revoked: 'false' } },
      { error: { ...offline.error, dispatch: 'invalid' } },
      { versionMismatch: { ...mismatch, clientVersion: {} } },
      { error: { ...offline.error, versionMismatch: { ...mismatch, daemonVersion: {} } } },
      { versionMismatch: { ...mismatch, upgradeSide: 'other' } },
    ]) {
      const shell = mount(ready());
      await screen.findByTestId('remote-session');
      shell.spies.shellState.mockResolvedValueOnce({ ...offline, ...fields });
      await act(async () => { wake(); });
      expect(shell.spies.shellState).toHaveBeenCalledTimes(2);
      expect(shell.spies.connectHost).not.toHaveBeenCalled();
      expect(screen.queryByTestId('remote-session')).toBeNull();
      expect(screen.getByRole('alert')).toHaveTextContent('无法核实远程连接');
      await act(async () => { wake(); });
      expect(shell.spies.shellState).toHaveBeenCalledTimes(2);
      expect(shell.spies.connectHost).not.toHaveBeenCalled();
      shell.unmount();
    }
  });
});
