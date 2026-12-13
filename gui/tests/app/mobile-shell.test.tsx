/**
 * Unit tests for `MobileShellRoot`, `createMobileCapabilities`, and `getMobileShellBridge`.
 *
 * Verifies the unpaired pairing journey, connected `<App />` mounting with
 * read-only `ownerScope` capabilities, host switching retiring the prior
 * `ManagedBackendConnection`, major protocol version mismatch upgrade hints,
 * non-blocking write revision skew banner, and revocation cleanup.
 */

import { describe, expect, it, vi, afterEach } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { App } from '../../src/App';
import {
  MobileShellRoot,
  createMobileCapabilities,
  getMobileShellBridge,
  type ManagedBackendConnection,
  type MobilePublicDescriptor,
  type MobileShellBridge,
  type MobileShellState,
} from '../../src/app/backend';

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
        expiresAtMs: 1794412800000,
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

    await screen.findByText('Office PC');
    expect(screen.queryByText('请先登录')).toBeNull();
    const caps = createMobileCapabilities('u:verified-owner');
    expect(await caps.account.getAccountState?.()).toEqual({
      account: { status: 'authenticated', owner: 'u:verified-owner' },
      device: { status: 'ready' },
    });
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
        kind: 'write-revision-skew',
        disabledMethods: ['message.send'],
        message: '当前与目标电脑存在版本差异，部分写入已停用（message.send）。',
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
    render(
      <MobileShellRoot
        bridge={bridge}
        renderConnected={({ hostKey, connection }) => {
          if (!connections.includes(connection)) connections.push(connection);
          return <div data-testid="mounted-app">{hostKey}</div>;
        }}
      />,
    );

    await screen.findByText(`${hostA}:1:1`);
    expect(screen.getByRole('status')).toHaveTextContent('message.send');
    expect(connections).toHaveLength(1);
    const firstConnection = connections[0];

    fireEvent.change(screen.getByLabelText('切换目标电脑'), {
      target: { value: hostB },
    });

    await screen.findByText(`${hostB}:2:4`);
    expect(spies.switchHost).toHaveBeenCalledWith(hostB);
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
  });

  it.each([
    ['HOST_BRIDGE_TRANSPORT_ERROR', 'not-dispatched', true],
    ['TRANSPORT_ERROR', 'not-dispatched', true],
    ['HOST_BRIDGE_TRANSPORT_ERROR', 'dispatched', false],
    ['TRANSPORT_ERROR', 'dispatched', true],
    ['TRANSPORT_ERROR', 'unknown', true],
    ['TRANSPORT_ERROR', undefined, true],
    ['TRANSPORT_ERROR', 'legacy-dispatch', true],
    ['INVALID_ARGUMENT', 'not-dispatched', false],
  ] as const)('handles %s with dispatch %s (retires=%s)', async (code, dispatch, retires) => {
    const targetHost = 'h.eeeeeeeeeeeeeeeeeeeeeeeeee';
    const hosts = [{ targetHost, label: 'Desk PC', port: 7448, active: true, paired: true }];
    const { bridge, setState, spies } = makeBridge({
      status: 'connected',
      targetHost,
      hosts,
      descriptor: makeDescriptor('1:1'),
    });
    const expectedDispatch = dispatch === 'dispatched' || dispatch === 'unknown' ? dispatch : 'not-dispatched';
    const error = { code, dispatch: expectedDispatch, message: 'request failed' } as const;
    spies.invoke.mockImplementationOnce(async () => {
      if (retires) {
        setState({ status: 'disconnected', targetHost, hosts, error });
      }
      throw { code, message: error.message, ...(dispatch === undefined ? {} : { dispatch }) };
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
      await expect(original.client.daemon.status({})).rejects.toMatchObject({ code, dispatch: expectedDispatch });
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
});
