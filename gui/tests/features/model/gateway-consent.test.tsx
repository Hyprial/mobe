import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { UserProviderToolsInspectResult, UserProviderToolsInstallResult } from '../../../src/client/generated/types';
import { ServicesView } from '../../../src/features/settings';
import { DeviceTools, EngineSetup, LocalModelAccounts, ProviderRequestError, type ProviderAccountsApi } from '../../../src/features/model';
import { renderWithNotifications } from '../../support/notify-harness';

function inspection(service: UserProviderToolsInspectResult['service']): UserProviderToolsInspectResult {
  return { tool: 'magpie', state: 'installed', service, version: '0.1.6569', automatic: false,
    compatibility: 'supported', platform: 'Darwin/arm64' };
}

function accounts(service: UserProviderToolsInspectResult['service']) {
  return {
    tools: { inspect: vi.fn(async () => inspection(service)) },
    list: vi.fn<ProviderAccountsApi['list']>().mockResolvedValue([]),
    catalog: vi.fn(async () => ({ choices: [], capabilities: [] })),
    importKey: vi.fn(async () => undefined),
  };
}

const approval = () => screen.findByRole('button', { name: '允许并读取服务商' });
const empty = () => screen.findByText('还没有本机模型账号');

describe('model account reads that can register or start Magpie', () => {
  it.each([['unregistered', '未注册'], ['stopped', '未启动'], ['unknown', '状态未知']] as const)(
    'inspects %s and requires a deliberate action before either gateway read', async (service, detail) => {
      const api = accounts(service);
      const user = userEvent.setup();
      renderWithNotifications(<LocalModelAccounts api={api} />);
      const allow = await approval();
      expect(api.tools.inspect).toHaveBeenCalledWith({ tool: 'magpie' });
      expect(document.body).toHaveTextContent(detail);
      expect(document.body).toHaveTextContent('启动');
      expect(api.list).not.toHaveBeenCalled();
      expect(api.catalog).not.toHaveBeenCalled();
      await user.dblClick(allow);
      expect(await empty()).toBeVisible();
      expect(api.list).toHaveBeenCalledTimes(1);
      expect(api.catalog).toHaveBeenCalledTimes(1);
      expect(api.importKey).not.toHaveBeenCalled();
    },
  );

  it('does not assume that an older connection without inspection already has a running service', async () => {
    const api = accounts('running');
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={{ ...api, tools: undefined }} />);
    const allow = await approval();
    expect(document.body).toHaveTextContent('无法检测');
    expect(api.list).not.toHaveBeenCalled();
    expect(api.catalog).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: '自动安装' })).toBeNull();
    await user.click(allow);
    expect(await empty()).toBeVisible();
  });

  it('does not ask for a running service', async () => {
    const api = accounts('running');
    renderWithNotifications(<LocalModelAccounts api={api} />);
    expect(await empty()).toBeVisible();
    expect(api.tools.inspect).toHaveBeenCalledTimes(1);
    expect(api.list).toHaveBeenCalledTimes(1);
    expect(api.catalog).toHaveBeenCalledTimes(1);
  });

  it.each([
    [undefined, '重新检查'],
    ['service-unavailable', '重试注册并读取账号'],
    ['gateway-timeout', '重新检查'],
  ] as const)('rechecks a failed registration (%s) without reusing consent', async (reason, retry) => {
    const api = accounts('unregistered');
    api.list.mockRejectedValueOnce(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'not-dispatched', 'user.provider.list', reason));
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={api} />);
    await user.click(await approval());
    const error = await screen.findByRole('alert');
    expect(error).toHaveTextContent('Magpie');
    expect(api.catalog).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: retry }));
    expect(await approval()).toBeVisible();
    expect(api.list).toHaveBeenCalledTimes(1);
    expect(api.catalog).not.toHaveBeenCalled();
    const checks = api.tools.inspect.mock.calls.length;
    api.tools.inspect.mockResolvedValue(inspection('running'));
    await user.click(screen.getByRole('button', { name: '重新检查' }));
    expect(api.tools.inspect).toHaveBeenCalledTimes(checks + 1);
    expect(await empty()).toBeVisible();
    expect(api.list).toHaveBeenCalledTimes(2);
    expect(api.catalog).toHaveBeenCalledTimes(1);
  });

  it('checks again after an inspection error without dispatching either account read', async () => {
    const api = accounts('running');
    api.tools.inspect.mockRejectedValueOnce(new Error('private diagnostic'));
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={api} />);
    expect(await screen.findByText(/检测失败/)).toBeVisible();
    expect(document.body).not.toHaveTextContent('private diagnostic');
    expect(api.list).not.toHaveBeenCalled();
    expect(api.catalog).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: '重新检查' }));
    expect(await empty()).toBeVisible();
  });

  it('waits for a fresh decision if the service is still stopped and ignores recheck results after leaving', async () => {
    const api = accounts('stopped');
    const user = userEvent.setup();
    const view = renderWithNotifications(<LocalModelAccounts api={api} />);
    const first = await approval();
    const recheck = () => user.click(screen.getByRole('button', { name: '重新检查' }));
    await recheck();
    expect(await approval()).toBeVisible();
    expect(api.tools.inspect).toHaveBeenCalledTimes(2);
    expect(first).not.toBeInTheDocument();
    first.click();
    let resolve!: () => void;
    api.tools.inspect.mockImplementationOnce(() => new Promise(done => {
      resolve = () => done(inspection('running'));
    }));
    await recheck();
    expect(api.tools.inspect).toHaveBeenCalledTimes(3);
    view.unmount();
    await act(async () => resolve());
    expect(api.list).not.toHaveBeenCalled();
    expect(api.catalog).not.toHaveBeenCalled();
  });

  it('never treats an inspection for a different tool as proof Magpie is running', async () => {
    const api = accounts('running');
    api.tools.inspect.mockResolvedValueOnce({ ...inspection('running'), tool: 'codex' });
    renderWithNotifications(<LocalModelAccounts api={api} />);
    expect(await approval()).toBeVisible();
    expect(screen.getByText('检测失败')).toBeVisible();
    expect(api.list).not.toHaveBeenCalled();
    expect(api.catalog).not.toHaveBeenCalled();
  });

  it('discards an inspection that finishes after leaving the account page', async () => {
    const api = accounts('running');
    let finish!: () => void;
    api.tools.inspect.mockImplementationOnce(() => new Promise(resolve => {
      finish = () => resolve(inspection('running'));
    }));
    const view = renderWithNotifications(<LocalModelAccounts api={api} />);
    await waitFor(() => expect(api.tools.inspect).toHaveBeenCalledTimes(1));
    view.unmount();
    await act(async () => { finish(); });
    expect(api.list).not.toHaveBeenCalled();
    expect(api.catalog).not.toHaveBeenCalled();
  });

  it('hides the previous device during a slow check and after a failed read of the new device', async () => {
    const a = accounts('running');
    const b = accounts('running');
    a.list.mockResolvedValue([{ provider: 'previous-device', keys: [], accounts: [], enabled: true }]);
    let finish!: () => void;
    b.tools.inspect.mockImplementationOnce(() => new Promise(resolve => {
      finish = () => resolve(inspection('running'));
    }));
    b.list.mockRejectedValueOnce(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'not-dispatched'));
    const user = userEvent.setup();
    function Switch() {
      const [api, setApi] = useState(a);
      return <><button onClick={() => setApi(b)}>切换连接</button><LocalModelAccounts api={api} /></>;
    }
    renderWithNotifications(<Switch />);
    expect(await screen.findByText('previous-device')).toBeVisible();
    await user.click(screen.getByText('切换连接'));
    expect(screen.queryByText('previous-device')).toBeNull();
    expect(b.list).not.toHaveBeenCalled();
    await act(async () => { finish(); });
    expect(await screen.findByRole('alert')).toBeVisible();
    expect(screen.queryByText('previous-device')).toBeNull();
    expect(b.catalog).not.toHaveBeenCalled();
  });

  it('drops old approval and a late account read when the connection changes', async () => {
    const a = accounts('stopped');
    const b = accounts('unregistered');
    let resolve!: (value: []) => void;
    a.list.mockImplementationOnce(() => new Promise<[]>(done => { resolve = done; }));
    const user = userEvent.setup();
    function Switch() {
      const [api, setApi] = useState(a);
      return <><button onClick={() => setApi(b)}>换设备</button><LocalModelAccounts api={api} /></>;
    }
    renderWithNotifications(<Switch />);
    await user.click(await approval());
    await waitFor(() => expect(a.list).toHaveBeenCalledTimes(1));
    await user.click(screen.getByText('换设备'));
    await act(async () => { resolve([]); });
    expect(await approval()).toBeVisible();
    expect(document.body).toHaveTextContent('未注册');
    expect(a.catalog).not.toHaveBeenCalled();
    expect(b.list).not.toHaveBeenCalled();
    expect(b.catalog).not.toHaveBeenCalled();
  });
});

describe('account reads on other surfaces', () => {
  it.each(['unregistered', 'stopped'] as const)('waits before loading the services summary when %s', async service => {
    const api = accounts(service);
    const user = userEvent.setup();
    renderWithNotifications(<ServicesView currentOrgId={null} providers={api} />);
    await act(async () => {});
    expect(api.list).not.toHaveBeenCalled();
    expect(api.catalog).not.toHaveBeenCalled();
    expect(await approval()).toBeVisible();
    await user.click(screen.getByRole('tab', { name: '共享给我' }));
    expect(screen.queryByRole('button', { name: '允许并读取服务商' })).toBeNull();
    await user.click(screen.getByRole('tab', { name: '本机服务' }));
    expect(await approval()).toBeVisible();
    expect(api.list).not.toHaveBeenCalled();
    await user.click(await approval());
    expect(await screen.findByText(/已配置 0 个服务商/)).toBeVisible();
    expect(api.list).toHaveBeenCalledTimes(1);
    expect(api.catalog).toHaveBeenCalledTimes(1);
    expect(api.importKey).not.toHaveBeenCalled();
  });

  it('keeps installation on the account and dependency pages, outside the services summary', async () => {
    const api = accounts('unknown');
    api.tools.inspect.mockResolvedValue({ ...inspection('unknown'), state: 'missing', automatic: true, version: '' });
    const tools = { ...api.tools, install: vi.fn(), operation: vi.fn(), cancel: vi.fn() };
    renderWithNotifications(<ServicesView currentOrgId={null} providers={{ ...api, tools }} />);
    expect(await approval()).toBeVisible();
    expect(screen.queryByRole('button', { name: '自动安装' })).toBeNull();
    expect(api.list).not.toHaveBeenCalled();
    expect(api.catalog).not.toHaveBeenCalled();
    expect(tools.install).not.toHaveBeenCalled();
  });

  it('asks again before retrying a failed service operation on the engine setup page', async () => {
    const api = accounts('unregistered');
    const inspect = vi.fn().mockImplementation(async ({ tool }) => ({
      ...inspection(tool === 'magpie' ? 'unregistered' : 'on-demand'), tool,
    }));
    api.list.mockRejectedValueOnce(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'not-dispatched'));
    const user = userEvent.setup();
    renderWithNotifications(<EngineSetup api={{ ...api, tools: { inspect } }} />);
    expect(await approval()).toBeVisible();
    expect(screen.getByText(/可先选择服务商/)).toBeVisible();
    expect(api.list).not.toHaveBeenCalled();
    await user.click(await approval());
    const retry = await screen.findByRole('button', { name: '重新读取' });
    expect(api.list).toHaveBeenCalledTimes(1);
    await user.click(retry);
    expect(api.list).toHaveBeenCalledTimes(1);
    expect(api.catalog).not.toHaveBeenCalled();
    expect(await approval()).toBeVisible();
    await user.click(await approval());
    expect(await screen.findByText(/目录中没有匹配的服务商/)).toBeVisible();
    expect(api.list).toHaveBeenCalledTimes(2);
    expect(api.catalog).toHaveBeenCalledTimes(1);
    expect(api.importKey).not.toHaveBeenCalled();
  });

  it('offers an installation guide before reading accounts if Magpie is missing', async () => {
    const api = accounts('running');
    api.tools.inspect.mockResolvedValue({ ...inspection('unknown'), state: 'missing', version: '' });
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={api} />);
    expect(await approval()).toBeVisible();
    await user.click(screen.getByRole('button', { name: '查看安装指引' }));
    expect(screen.getByText(/按官方指引安装后/)).toBeVisible();
    expect(api.list).not.toHaveBeenCalled();
    expect(api.catalog).not.toHaveBeenCalled();
  });
});

describe('one-click Magpie install next to the account list', () => {
  const missing: UserProviderToolsInspectResult = {
    ...inspection('unknown'), state: 'missing', automatic: true, version: '',
  };

  it.each([
    ['download', '请检查网络或代理设置'],
    ['integrity', '校验不对'],
  ] as const)('keeps why a %s failure happened after the request settles', async (reason, copy) => {
    const api = accounts('unknown');
    api.tools.inspect.mockResolvedValue(missing);
    const install = vi.fn(async () => ({
      phase: 'failed' as const, reason, operationId: 'task', received: 0, total: 0,
    }));
    const tools = { ...api.tools, install, operation: vi.fn(), cancel: vi.fn() };
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={{ ...api, tools }} />);
    await user.click(await screen.findByRole('button', { name: '自动安装' }));
    await user.click(screen.getByRole('button', { name: '确认下载安装' }));
    await waitFor(() => expect(install).toHaveBeenCalledOnce());
    await act(async () => {});
    expect(screen.getByRole('button', { name: '重试安装' })).toBeEnabled();
    expect(document.body).toHaveTextContent(copy);
    expect(screen.getByRole('button', { name: '查看安装指引' })).toBeVisible();
    expect(api.list).not.toHaveBeenCalled();
  });

  it.each([
    ['failed', 'download', '安装失败：连不上下载地址。请检查网络或代理设置后重试，或按指引手动安装。'],
    ['failed', 'integrity', '安装失败：下载的文件校验不对，没有安装。请重试，或按指引手动安装。'],
    ['failed', 'destination', '安装失败：不能写入 ~/.local/bin。请检查该目录的权限，以及是否已经装过 Magpie。'],
    ['failed', 'space', '安装失败：磁盘空间不够。请清理后重试。'],
    ['failed', 'slow', '安装失败：下载太慢，已停止。请稍后重试，或按指引手动安装。'],
    ['failed', 'server', '安装失败：下载地址返回了错误。请稍后重试，或按指引手动安装。'],
    ['failed', 'disk', '安装失败：写入文件时出错。请重试，或按指引手动安装。'],
    ['failed', 'future-reason', '安装失败。请重试，或按指引手动安装。'],
    ['canceled', '', '已取消安装'],
  ] as const)('keeps a %s %s reason until 重新检查 is pressed on the account page', async (phase, reason, copy) => {
    const api = accounts('unknown');
    api.tools.inspect.mockResolvedValue(missing);
    const install = vi.fn(async (): Promise<UserProviderToolsInstallResult> => ({
      phase, reason: reason as UserProviderToolsInstallResult['reason'], operationId: 'task', received: 0, total: 0,
    }));
    const tools = { ...api.tools, install, operation: vi.fn(), cancel: vi.fn() };
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={{ ...api, tools }} />);
    await user.click(await screen.findByRole('button', { name: '自动安装' }));
    const checks = api.tools.inspect.mock.calls.length;
    await user.click(screen.getByRole('button', { name: '确认下载安装' }));
    const notice = await screen.findByText(copy, { selector: '[role="status"]' });
    expect(notice.textContent).toBe(copy);
    if (reason !== 'download') expect(notice).not.toHaveTextContent(/网络|代理/);
    const again = screen.getByRole('button', { name: '重新检查' });
    await act(async () => {});
    expect(again).toBeEnabled();
    expect(api.tools.inspect).toHaveBeenCalledTimes(checks);
    expect(screen.getAllByRole('button', { name: /重新检/ })).toEqual([again]);
    await user.click(again);
    await waitFor(() => expect(api.tools.inspect.mock.calls.length).toBeGreaterThan(checks));
    expect(await screen.findByRole('button', { name: '自动安装' })).toBeEnabled();
    expect(document.body).not.toHaveTextContent(copy);
  });

  it.each([
    ['failed', 'download', '请检查网络或代理设置'],
    ['canceled', '', '已取消安装'],
  ] as const)('keeps a %s %s reason with one 重新检查 on the dependency page', async (phase, reason, copy) => {
    const api = accounts('unknown');
    api.tools.inspect.mockResolvedValue(missing);
    const install = vi.fn(async () => ({ phase, reason, operationId: 'task', received: 0, total: 0 }));
    const tools = { ...api.tools, install, operation: vi.fn(), cancel: vi.fn() };
    const user = userEvent.setup();
    renderWithNotifications(<DeviceTools api={{ ...api, tools }} magpieOnly />);
    await user.click(await screen.findByRole('button', { name: '自动安装' }));
    const checks = api.tools.inspect.mock.calls.length;
    await user.click(screen.getByRole('button', { name: '确认下载安装' }));
    await waitFor(() => expect(document.body).toHaveTextContent(copy));
    expect(api.tools.inspect).toHaveBeenCalledTimes(checks);
    await user.click(screen.getByRole('button', { name: /重新检查/ }));
    await waitFor(() => expect(api.tools.inspect.mock.calls.length).toBeGreaterThan(checks));
    expect(await screen.findByRole('button', { name: '自动安装' })).toBeEnabled();
    expect(document.body).not.toHaveTextContent(copy);
  });

  const receipt = (phase: 'downloading' | 'canceled' | 'installed') =>
    ({ phase, reason: '' as const, operationId: 'task', received: 1, total: 2 });

  it('keeps consent secondary and pressable when the Magpie executable is missing and service status is unknown', async () => {
    const api = accounts('unknown');
    api.tools.inspect.mockResolvedValue(missing);
    const tools = { ...api.tools, install: vi.fn(), operation: vi.fn(), cancel: vi.fn() };
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={{ ...api, tools }} />);
    const allow = await approval();
    await user.click(screen.getByRole('button', { name: '自动安装' }));
    expect(screen.getByRole('button', { name: '确认下载安装' })).toHaveClass('ui-button--primary');
    expect(allow).toHaveClass('ui-button--secondary');
    expect(allow).toBeEnabled();
    expect(screen.queryByText(/mobe 会先连接已有网关/)).toBeNull();
    expect(screen.queryByText(/若已有运行中的网关，也可直接尝试读取/)).toBeNull();
    expect(api.list).not.toHaveBeenCalled();
    await user.click(allow);
    expect(await empty()).toBeVisible();
    expect(api.list).toHaveBeenCalledTimes(1);
    expect(tools.install).not.toHaveBeenCalled();
  });

  it('shows one short line before confirmation and keeps the download facts under closed details', async () => {
    const api = accounts('unknown');
    api.tools.inspect.mockResolvedValue(missing);
    const tools = { ...api.tools, install: vi.fn(), operation: vi.fn(), cancel: vi.fn() };
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={{ ...api, tools }} />);
    await user.click(await screen.findByRole('button', { name: '自动安装' }));
    const summary = screen.getByText('从 GitHub 下载 Magpie，约 100 MB，不需要管理员权限');
    expect(summary).toBeVisible();
    const more = screen.getByText('详细信息');
    const details = more.closest('details')!;
    expect(details).not.toHaveAttribute('open');
    expect(summary.closest('details')).toBeNull();
    await user.click(more);
    expect(details).toHaveAttribute('open');
    expect(within(details).getByText(/yetone\/magpie-releases/)).toBeVisible();
    expect(details).toHaveTextContent('0.1.7042');
    expect(details).toHaveTextContent(/105[,，\s]?395[,，\s]?586/);
    expect(details).toHaveTextContent('SHA-256');
    expect(details).toHaveTextContent('~/.local/bin/magpie');
    expect(details).toHaveTextContent('不会覆盖文件或启动服务');
    expect(tools.install).not.toHaveBeenCalled();
  });

  it('shows progress in whole MB and says it will go on checking by itself', async () => {
    const api = accounts('unknown');
    api.tools.inspect.mockResolvedValue(missing);
    const running = { ...receipt('downloading'), received: 47185920, total: 112337058 };
    const tools = {
      ...api.tools, install: vi.fn(async () => running), operation: vi.fn(async () => running), cancel: vi.fn(),
    };
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={{ ...api, tools }} />);
    await user.click(await screen.findByRole('button', { name: '自动安装' }));
    expect(document.body).toHaveTextContent('请安装 Magpie 后重新检查');
    await user.click(screen.getByRole('button', { name: '确认下载安装' }));
    expect(await screen.findByText('正在下载 · 45 / 107 MB')).toBeVisible();
    expect(screen.getByText('正在安装，装好后会自动继续检查。')).toBeVisible();
    expect(document.body).not.toHaveTextContent('请安装 Magpie 后重新检查');
  });

  it('draws 重试安装 the same way as 查看安装指引', async () => {
    const api = accounts('unknown');
    api.tools.inspect.mockResolvedValue(missing);
    const install = vi.fn(async () => ({
      phase: 'failed' as const, reason: 'download' as const, operationId: 'task', received: 0, total: 0,
    }));
    const tools = { ...api.tools, install, operation: vi.fn(), cancel: vi.fn() };
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={{ ...api, tools }} />);
    await user.click(await screen.findByRole('button', { name: '自动安装' }));
    await user.click(screen.getByRole('button', { name: '确认下载安装' }));
    const retry = await screen.findByRole('button', { name: '重试安装' });
    expect(retry).toHaveClass('ui-button--secondary', 'ui-button--sm');
    expect(screen.getByRole('button', { name: '查看安装指引' })).toHaveClass('ui-button--secondary', 'ui-button--sm');
  });

  it('cancels a running download, polls to its end and installs again', async () => {
    const api = accounts('unknown');
    api.tools.inspect.mockResolvedValue(missing);
    let stopping = false;
    const install = vi.fn().mockResolvedValueOnce(receipt('downloading')).mockResolvedValue(receipt('installed'));
    const operation = vi.fn(async () => receipt(stopping ? 'canceled' : 'downloading'));
    const cancel = vi.fn(async () => { stopping = true; return receipt('downloading'); });
    const tools = { ...api.tools, install, operation, cancel };
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={{ ...api, tools }} />);
    await user.click(await screen.findByRole('button', { name: '自动安装' }));
    await user.click(screen.getByRole('button', { name: '确认下载安装' }));
    expect(await screen.findByRole('progressbar')).toBeVisible();
    expect(screen.getByRole('button', { name: '重新检查' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '允许并读取服务商' })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: '取消安装' }));
    expect(await screen.findByText(/已取消安装/, {}, { timeout: 3000 })).toBeVisible();
    expect(cancel).toHaveBeenCalledExactlyOnceWith({ operationId: 'task' });
    expect(operation).toHaveBeenCalledWith({ operationId: 'task' });
    await waitFor(() => expect(screen.getByRole('button', { name: '重新检查' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: '自动安装' }));
    await user.click(screen.getByRole('button', { name: '确认下载安装' }));
    await waitFor(() => expect(install).toHaveBeenCalledTimes(2));
    expect(api.list).not.toHaveBeenCalled();
  });

  it('keeps a running download when the dependency page checks again', async () => {
    const api = accounts('unknown');
    api.tools.inspect.mockResolvedValue(missing);
    const tools = {
      ...api.tools, install: vi.fn(async () => receipt('downloading')),
      operation: vi.fn(async () => receipt('downloading')), cancel: vi.fn(),
    };
    const user = userEvent.setup();
    renderWithNotifications(<DeviceTools api={{ ...api, tools }} magpieOnly />);
    await user.click(await screen.findByRole('button', { name: '自动安装' }));
    await user.click(screen.getByRole('button', { name: '确认下载安装' }));
    await user.click(await screen.findByRole('button', { name: '我已安装，重新检查' }));
    expect(await screen.findByRole('button', { name: '取消安装' })).toBeVisible();
    expect(screen.getByRole('progressbar')).toBeVisible();
  });

  it('asks for consent to start the service once the download is installed', async () => {
    const api = accounts('unknown');
    api.tools.inspect.mockResolvedValueOnce(missing).mockResolvedValue(inspection('unregistered'));
    const install = vi.fn(async () => ({
      phase: 'installed' as const, reason: '' as const, operationId: 'task', received: 1, total: 1,
    }));
    const tools = { ...api.tools, install, operation: vi.fn(), cancel: vi.fn() };
    const user = userEvent.setup();
    renderWithNotifications(<LocalModelAccounts api={{ ...api, tools }} />);
    await user.click(await screen.findByRole('button', { name: '自动安装' }));
    await user.click(screen.getByRole('button', { name: '确认下载安装' }));
    expect(await screen.findByText(/服务未注册/)).toBeVisible();
    expect(await approval()).toBeVisible();
    expect(api.list).not.toHaveBeenCalled();
  });

  it.each(['unregistered', 'stopped'] as const)(
    'says where to go next on the dependency page when the installed service is %s', async service => {
      const api = accounts(service);
      renderWithNotifications(<DeviceTools api={api} />);
      expect(await screen.findByText(/到「本机模型账号」/)).toBeVisible();
    },
  );

  it('shows the Magpie version without judging it and keeps the judgement for Pi', async () => {
    const api = accounts('running');
    const inspect = vi.fn().mockImplementation(async ({ tool }) => ({
      ...inspection(tool === 'magpie' ? 'running' : 'on-demand'), tool, compatibility: 'unsupported',
      version: tool === 'magpie' ? '99.0.0-next' : '9.9.9',
    }));
    renderWithNotifications(<DeviceTools api={{ ...api, tools: { inspect } }} />);
    const magpie = (await screen.findByText('已安装 · 99.0.0-next · 服务运行中')).closest('.device-tools__row');
    expect(magpie).not.toHaveTextContent('查看安装指引');
    const pi = screen.getByRole('button', { name: '查看 Pi 版本' }).closest('.device-tools__row');
    expect(pi).toHaveTextContent('已安装 · 版本不兼容 · 按需运行');
    expect(pi).toHaveTextContent('查看安装指引');
  });

  it('goes on to account setup with any Magpie version', async () => {
    const api = accounts('running');
    const inspect = vi.fn().mockImplementation(async ({ tool }) => ({
      ...inspection(tool === 'magpie' ? 'running' : 'on-demand'), tool,
      compatibility: tool === 'magpie' ? 'unsupported' : 'supported', version: '99.0.0',
    }));
    renderWithNotifications(<DeviceTools api={{ ...api, tools: { inspect } }} engine="codex" />);
    expect(await screen.findByText(/Magpie 99\.0\.0/)).toBeVisible();
    expect(screen.queryByText(/请核对检测结果|兼容/)).toBeNull();
  });

  it('adds no next step once the service is running', async () => {
    const api = accounts('running');
    renderWithNotifications(<DeviceTools api={api} />);
    expect(await screen.findByText(/服务运行中/)).toBeVisible();
    expect(screen.queryByText(/到「本机模型账号」/)).toBeNull();
  });
});
