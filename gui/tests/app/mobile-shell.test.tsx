/**
 * Unit tests for `MobileShellRoot`, `createMobileCapabilities`, and `getMobileShellBridge`.
 *
 * Verifies the unpaired pairing journey, connected `<App />` mounting with
 * the account of the handshake, host switching retiring the prior
 * `ManagedBackendConnection`, major protocol version mismatch upgrade hints,
 * non-blocking write revision skew banner, and revocation cleanup.
 */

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
import { createMobileTransport, normalizeMobileMethods } from '../../src/app/backend/mobile-shell';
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
    options = mode) {
    const setup = makeBridge(initial);
    const bridge = { ...setup.bridge, ...streams };
    let current: Capture | undefined;
    const view = render(<MobileShellRoot {...options} bridge={bridge} pollIntervalMs={60_000}
      renderConnected={props => { current = props; return <div data-testid="remote-session">{props.hostKey}</div>; }} />);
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
