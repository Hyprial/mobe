import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { HttpTransport } from '../../../src/client';
import { createGeneratedClient } from '../../../src/client/generated';
import { createProviderAccountsApi, EngineSetup, LocalModelAccounts } from '../../../src/features/model';
import { ServicesView } from '../../../src/features/settings';
import { renderWithNotifications } from '../../support/notify-harness';

const list = 'user.provider.list';
const catalog = 'user.provider.catalog';
const version = '后台未接受这次读取参数，请核对客户端与后台版本';
const manual = '允许并查看账号列表';
const connected = { connectOnly: true };
const directory = { includeDirectory: true, connectOnly: true };

function fixture(service: 'running' | 'stopped' = 'running') {
  const calls: [string, unknown][] = [];
  const state = {
    service, reject: '', stopBefore: '', inspect: 0, error: {} as Record<string, unknown>, status: 400, legacy: false,
  };
  const client = createGeneratedClient(new HttpTransport({
    baseUrl: 'http://127.0.0.1:47831/', token: 'test',
    fetch: async (input, init) => {
      const method = String(input).split('/').pop()!;
      const params = JSON.parse(String(init?.body));
      const receipt = { method, schemaVersion: 1, requestId: 'result' };
      if (method !== 'user.provider.tools.inspect') calls.push([method, params]);
      else state.inspect++;
      if (method === state.stopBefore && params.connectOnly) {
        state.service = 'stopped';
        state.stopBefore = '';
        return Response.json({ ...receipt, ok: false, code: 'SERVICE_UNAVAILABLE', dispatch: 'dispatched',
          data: { reason: 'gateway-offline' } }, { status: 503 });
      }
      if (state.reject === method && (params.connectOnly || state.legacy)) {
        return Response.json({ ...receipt, ok: false, code: 'INVALID_ARGUMENT', dispatch: 'not-dispatched',
          message: 'private diagnostic', ...state.error }, { status: state.status });
      }
      const result = method === list
        ? { providers: [{ provider: 'example', accounts: [], keys: [{ keyId: 'item', enabled: true }], enabled: true }] }
        : method === catalog ? { choices: [], capabilities: [] }
        : { tool: params.tool, state: 'installed', service: state.service, automatic: false, version: '1' };
      return Response.json({ ...receipt, ok: true, result, dispatch: 'dispatched' });
    },
  }));
  return { api: createProviderAccountsApi({ client })!, calls, state };
}

describe('model gateway service consent on the wire', () => {
  it('connects to a running gateway for every automatic read', async () => {
    const { api, calls } = fixture();
    renderWithNotifications(<LocalModelAccounts api={api} />);
    await screen.findByText('example');
    expect(calls).toEqual([[list, connected], [catalog, directory]]);
  });

  it('can start only for the approved list, never the following directory or a later refresh', async () => {
    const { api, calls, state } = fixture('stopped');
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={api} />);
    const allow = await screen.findByRole('button', { name: '允许并读取服务商' });
    expect(calls).toEqual([]);
    await user.dblClick(allow);
    await screen.findByText('example');
    expect(calls).toEqual([[list, {}], [catalog, directory]]);
    state.service = 'running';
    await user.click(screen.getByRole('button', { name: '刷新' }));
    await waitFor(() => expect(calls.slice(2)).toEqual([[list, connected], [catalog, directory]]));
  });

  it.each([list, catalog])('keeps a stopped gateway off when service state changes before %s', async method => {
    const { api, state, calls } = fixture();
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={api} />);
    await screen.findByText('example');
    state.stopBefore = method;
    await user.click(screen.getByRole('button', { name: '刷新' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(method === list ? '当前显示上次读取结果' : '目录读取失败');
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    expect(screen.getByText('example')).toBeVisible();
    expect(screen.queryByRole('button', { name: manual })).toBeNull();
    const before = [[list, connected], [catalog, directory], [list, connected]];
    if (method === catalog) before.push([catalog, directory]);
    expect(calls).toEqual(before);
    await user.click(screen.getByRole('button', { name: '重新检查' }));
    const allow = await screen.findByRole('button', { name: '允许并读取服务商' });
    expect(calls).toEqual(before);
    await user.dblClick(allow);
    await screen.findByText('example');
    expect(calls).toEqual([...before, [list, {}], [catalog, directory]]);
  });

  it('does not unlock the legacy manual form on a compatibility read without a catalog port', async () => {
    const { api, state, calls } = fixture();
    state.reject = list;
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={{ ...api, catalog: undefined }} />);
    await user.click(await screen.findByRole('button', { name: manual }));
    expect(await screen.findByText('example')).toBeVisible();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    expect(screen.queryByRole('button', { name: '选择服务商' })).toBeNull();
    expect(calls).toEqual([[list, connected], [list, {}]]);
  });

  it.each(['accounts', 'services', 'setup'])('requires a single explicit legacy list on %s', async entry => {
    const { api, calls, state } = fixture();
    const user = userEvent.setup();
    state.reject = list;
    renderWithNotifications(entry === 'accounts' ? <LocalModelAccounts api={api} />
      : entry === 'services' ? <ServicesView currentOrgId={null} providers={api} /> : <EngineSetup api={api} />);
    const allow = await screen.findByRole('button', { name: manual });
    expect(document.body).toHaveTextContent(version);
    expect(document.body).toHaveTextContent('退出 mobe 后仍会运行');
    expect(document.body).not.toHaveTextContent('private diagnostic');
    expect(calls).toEqual([[list, connected]]);
    await user.dblClick(allow);
    expect(await screen.findByRole('alert')).toHaveTextContent('更新');
    expect(calls).toEqual([[list, connected], [list, {}]]);
    expect(screen.queryByRole('textbox', { name: /Key/ })).toBeNull();
    if (entry === 'accounts') {
      expect(screen.getByText('example')).toBeVisible();
      expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    }
    if (entry === 'services') expect(screen.getByText(/已配置 1 个服务商/)).toBeVisible();
  });

  it('rechecks instead of dropping connectOnly, and invalidates a pending choice on disconnection', async () => {
    const { api, calls, state } = fixture();
    state.reject = list;
    const user = userEvent.setup();
    const view = renderWithNotifications(<LocalModelAccounts api={api} />);
    await user.click(await screen.findByRole('button', { name: '重新检查' }));
    const stale = await screen.findByRole('button', { name: manual });
    expect(state.inspect).toBe(2);
    view.unmount();
    await user.click(stale);
    expect(calls).toEqual([[list, connected], [list, connected]]);
  });

  it.each(['stopped', 'running'] as const)('does not fall back on directory refusal after %s', async service => {
    const { api, calls, state } = fixture(service);
    state.reject = catalog;
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={api} />);
    if (service === 'stopped') await user.click(await screen.findByRole('button', { name: '允许并读取服务商' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(version);
    expect(screen.getByText('example')).toBeVisible();
    expect(screen.queryByRole('button', { name: manual })).toBeNull();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    expect(calls).toEqual([[list, service === 'stopped' ? {} : connected], [catalog, directory]]);
    state.service = 'running';
    state.reject = '';
    await user.click(screen.getByRole('button', { name: '重新检查' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '添加' })).toBeEnabled());
    expect(calls.slice(2)).toEqual([[list, connected], [catalog, directory]]);
  });

  it.each([
    { method: null }, { method: catalog }, { dispatch: 'unknown' }, { dispatch: 'dispatched' },
    { requestId: null }, { code: 'CALLER_NOT_AUTHORIZED' }, { code: 'CATALOG_MISMATCH' },
    { code: 'SERVICE_UNAVAILABLE', data: { reason: 'gateway-identity' } },
  ])('rejects an incompatible error receipt %j without allowing fallback', async error => {
    const { api, state, calls } = fixture();
    state.reject = list;
    state.error = error;
    renderWithNotifications(<LocalModelAccounts api={api} />);
    await screen.findByRole('alert');
    expect(screen.queryByRole('button', { name: manual })).toBeNull();
    expect(document.body).not.toHaveTextContent(version);
    expect(document.body).not.toHaveTextContent('private diagnostic');
    expect(calls).toEqual([[list, connected]]);
  });

  it('never treats an ordinary read failure as a compatibility choice', async () => {
    const { api, state, calls } = fixture('stopped');
    state.reject = list;
    state.legacy = true;
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={api} />);
    await user.click(await screen.findByRole('button', { name: '允许并读取服务商' }));
    await screen.findByRole('alert');
    expect(screen.queryByRole('button', { name: manual })).toBeNull();
    expect(calls).toEqual([[list, {}]]);
  });
});
