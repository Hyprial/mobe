import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { App } from '../src/App';
import { connectBrowserBackend } from '../src/app/backend';
import type { UserDeviceListResult } from '../src/client/generated/types';
import { connectContractMock } from '../src/dev/contract-mock';
import type { AccountActions, AccountProgress } from '../src/features/account';
import { stubAccountActions } from './support/account-actions';

async function settings(overrides: Partial<AccountActions> = {}) {
  const actions = { ...stubAccountActions(), ...overrides };
  const user = userEvent.setup();
  render(<App capabilities={{ account: actions }} />);
  await user.click(screen.getByRole('button', { name: '我的账号' }));
  await user.click(screen.getByRole('button', { name: '用户设置' }));
  return { user, actions };
}

const localNode = 'd.' + 'a1'.repeat(16);

async function deviceSession(state: 'ready' | 'bootstrap' | 'unconfirmed' | 'expired' | 'changed-owner', listed?: {
  node: string;
  devices: UserDeviceListResult['devices'];
}) {
  const owner = state === 'bootstrap' ? null : 'local-owner';
  const node = owner ? listed?.node ?? localNode : null;
  const ready = state !== 'bootstrap' && state !== 'unconfirmed';
  const results: Record<string, unknown> = {
    'onboarding.status': {
      ok: true, owner, authenticated: Boolean(owner), phase: owner ? 'serving' : 'bootstrap',
      ...(state === 'expired' ? { loginExpired: true } : {}),
      ...(state === 'changed-owner' ? { owner: 'other-owner', username: owner } : {}),
      deviceReady: ready, initialized: ready, nextActions: [], operations: [],
    },
    ...(owner ? { 'daemon.status': { phase: 'serving', running: true, version: '1.2.3' } } : {}),
    ...(listed ? { 'user.device.list': { devices: listed.devices } } : {}),
  };
  const methods = Object.keys(results)
    .map(name => ({ name, callable: true, state: 'available', mutates: false }));
  const { connection } = await connectBrowserBackend({
    location: { origin: window.location.origin, hash: '#grant=fixture', pathname: '/', search: '' },
    history: { replaceState: vi.fn() },
    storage: { getItem: () => null, setItem: vi.fn(), removeItem: vi.fn() },
    fetch: async input => {
      const path = new URL(String(input)).pathname;
      const envelope = { schemaVersion: 1, ok: true, requestId: 'fixture' };
      if (path === '/daemon/session') return Response.json({
        ...envelope, driver: listed ? 'contract-mock' : 'daemon', phase: owner ? 'ready' : 'bootstrap',
        view: 'fixture', generation: state, csrf: 'fixture',
        principal: { owner, node, actor: owner ? 'user:' + owner : null },
        catalog: {
          digest: 'sha256:catalog', declarationDigest: 'sha256:declaration', backendEpoch: state,
          httpContractVersion: 1, catalogVersion: '1', methodCount: methods.length, methods,
        },
      });
      const method = methods.find(item => path === '/daemon/request/' + item.name)?.name;
      if (!method) throw new Error('Unexpected device read');
      return Response.json({ ...envelope, method, dispatch: 'dispatched', result: results[method] }, {
        headers: { 'x-mobe-catalog-digest': 'sha256:catalog' },
      });
    },
  });
  expect(connection.descriptor.principalNode).toBe(node ?? undefined);
  expect(connection.methodAccess('user.device.list').available).toBe(Boolean(listed));
  return connection;
}

async function currentDeviceSurface(surface: string, count = 1) {
  const user = userEvent.setup();
  if (surface === '账号与登录') {
    await user.click(await screen.findByRole('button', { name: '我的账号' }));
    await user.click(await screen.findByRole('button', { name: '用户设置' }));
    await user.click(await screen.findByRole('button', { name: surface }));
    const region = await screen.findByRole('region', { name: surface });
    expect(region).toHaveTextContent('local-owner（本机账号）');
    return region;
  }
  await user.click(await screen.findByRole('button', { name: /^设备(?:：|$)/ }));
  const rows = within(await screen.findByRole('list', { name: surface }));
  expect(rows.getAllByRole('listitem')).toHaveLength(count);
  return rows.getByText('当前').closest('li')!;
}

describe('settings account surface', () => {
  it.each(['账号与登录', '设备列表'])('shows the ready daemon session node in %s without a device list', async surface => {
    const connection = await deviceSession('ready');
    render(<App backend={{ status: 'connected', connection }} />);
    const scope = await currentDeviceSurface(surface);
    const fields = surface === '账号与登录'
      ? within(scope).getByText('本机标识', { selector: 'dt' }).parentElement!.querySelectorAll('dd')
      : scope.querySelectorAll('.device-row__identity bdi');
    expect(fields).toHaveLength(1);
    expect(fields[0]).toBeVisible();
    expect(fields[0]?.textContent).toBe(localNode);
  });

  describe.each(['账号与登录', '设备列表'])('local identifier in %s', surface => {
    it.each(['unconfirmed', 'expired', 'changed-owner'] as const)('hides the session node for %s', async state => {
      const connection = await deviceSession(state);
      render(<App backend={{ status: 'connected', connection }} />);
      const scope = await currentDeviceSurface(surface);
      expect(scope).not.toHaveTextContent(localNode);
    });

    it('does not expose the computer identifier to a paired phone', async () => {
      const connection = await deviceSession('ready');
      const pairedAccount = { owner: 'user:local-owner', name: 'local-owner' };
      render(<App backend={{ status: 'connected', connection }} capabilities={{ pairedAccount }} />);
      const scope = await currentDeviceSurface(surface);
      expect(scope).not.toHaveTextContent(localNode);
    });
  });

  it.each(['unconfirmed', 'expired', 'changed-owner'] as const)('does not label a listed device as the local computer in settings for %s', async state => {
    const sample = await connectContractMock({ scenario: 'success', cases: { 'user.device.list': 'three-devices' } });
    const { devices } = await sample.connection.client.user.device.list({});
    sample.connection.retire();
    const current = devices.find(row => row.current)!;
    const connection = await deviceSession(state, { node: current.deviceId, devices });
    render(<App backend={{ status: 'connected', connection }} />);
    const scope = await currentDeviceSurface('账号与登录');
    expect(scope).not.toHaveTextContent(current.name);
    expect(scope).not.toHaveTextContent(current.deviceId);
    expect(scope).not.toHaveTextContent(/这台机器|本机标识/);
  });

  it('does not retain a previous device identifier in bootstrap', async () => {
    const connection = await deviceSession('ready');
    const view = render(<App backend={{ status: 'connected', connection }} />);
    expect(await currentDeviceSurface('账号与登录')).toHaveTextContent(localNode);
    const bootstrap = await deviceSession('bootstrap');
    connection.retire();
    await act(async () => view.rerender(<App backend={{ status: 'connected', connection: bootstrap }} />));
    expect(view.container).not.toHaveTextContent('local-owner');
    expect(view.container).not.toHaveTextContent(localNode);
  });

  it.each(['账号与登录', '设备列表'])('identifies this computer in %s when two online devices share a name', async surface => {
    const sample = await connectContractMock({ scenario: 'success', cases: { 'user.device.list': 'three-devices' } });
    const { devices } = await sample.connection.client.user.device.list({});
    sample.connection.retire();
    const current = devices.find(row => row.current)!;
    const other = devices.find(row => !row.current && row.presence === 'online')!;
    const connection = await deviceSession('ready', {
      node: current.deviceId, devices: [{ ...other, name: current.name }, current],
    });
    render(<App backend={{ status: 'connected', connection }} />);
    const scope = await currentDeviceSurface(surface, 2);
    await waitFor(() => expect(scope).toHaveTextContent(current.name));
    expect(scope).not.toHaveTextContent(other.deviceId);
    expect(scope).toHaveTextContent(current.deviceId);
    if (surface === '设备列表') {
      const remote = within(screen.getByRole('list', { name: surface })).getAllByRole('listitem').find(row => row !== scope);
      expect(remote).not.toHaveTextContent(current.deviceId);
    }
  });

  it.each(['账号与登录', '设备列表'])('never pairs a conflicting device with the verified local node in %s', async surface => {
    const sample = await connectContractMock({ scenario: 'success', cases: { 'user.device.list': 'three-devices' } });
    const { devices } = await sample.connection.client.user.device.list({});
    sample.connection.retire();
    const connection = await deviceSession('ready', { node: localNode, devices });
    render(<App backend={{ status: 'connected', connection }} />);
    const scope = await currentDeviceSurface(surface, devices.length);
    if (surface === '账号与登录') {
      expect(scope).not.toHaveTextContent(devices.find(row => row.current)!.name);
      expect(scope).toHaveTextContent(localNode);
    } else {
      expect(scope).not.toHaveTextContent(localNode);
    }
  });

  it('shares the real-event login progress panel in Settings', async () => {
    let progress!: (event: AccountProgress) => void;
    let finish!: (result: { status: 'authenticated'; owner: string }) => void;
    let signedIn = false;
    const getAccountState = vi.fn(async () => (signedIn ? {
      account: { status: 'authenticated' as const, owner: 'settings@example.invalid' },
      device: { status: 'ready' as const },
    } : {
      account: { status: 'unauthenticated' as const },
      device: { status: 'not-ready' as const },
    }));
    const { user } = await settings({
      getAccountState,
      authenticateAccount: () => new Promise((resolve) => { finish = resolve; }),
      subscribeAccountProgress: (listener) => {
        progress = listener;
        return () => {};
      },
    });
    await user.click(screen.getByRole('button', { name: '登录 mobe' }));

    act(() => progress({
      event: 'device',
      verificationUri: 'https://auth.example.invalid/device',
      userCode: 'SETTINGS',
      expiresIn: 300,
      interval: 5,
    }));
    expect(screen.getByText(/请在浏览器完成登录或注册/)).toBeInTheDocument();
    expect(screen.getByText('授权码：SETTINGS')).toBeInTheDocument();
    expect(screen.getByText(/切换账号.*取消授权.*重新登录.*新链接/)).toBeVisible();
    expect(screen.queryByText(/轮询间隔/)).not.toBeInTheDocument();

    signedIn = true;
    await act(async () => finish({
      status: 'authenticated',
      owner: 'settings@example.invalid',
    }));
    await user.click(await screen.findByRole('button', { name: '账号与登录' }));
    expect(await screen.findByText('settings@example.invalid（本机账号）')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '登录 mobe' })).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/设备状态：/)).not.toBeInTheDocument();
  });

  it('shows an unknown account receipt as unknown, never as completed', async () => {
    const getAccountState = vi.fn().mockResolvedValue({
      account: { status: 'unknown', message: '授权操作 op-9 仍在进行；请刷新以读取服务端回执。' },
      device: { status: 'not-ready' },
    });
    const { user } = await settings({ getAccountState });
    expect(await screen.findByText('授权操作 op-9 仍在进行；请刷新以读取服务端回执。')).toBeInTheDocument();
    expect(screen.queryByText('结果未确认，不视为已登录。')).not.toBeInTheDocument();
    expect(screen.queryByText('账号状态')).not.toBeInTheDocument();
    expect(screen.queryByText(/当前账号：/)).toBeNull();
    expect(getAccountState).toHaveBeenCalled();
    void user;
  });
});
