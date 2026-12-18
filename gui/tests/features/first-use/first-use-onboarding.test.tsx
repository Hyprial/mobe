/**
 * Behavior tests for DEV-UI-06 #522 F01-F04 and B01-B03 first-use onboarding
 * through the real SettingsPageRoute (deviceModule) and first-use components.
 */
import { resolve } from 'node:path';
import { readFileSync } from 'node:fs';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { App } from '../../../src/App';
import { PiGuideDialog } from '../../../src/app/first-use';
import { deviceModule } from '../../../src/app/routes/device';
import type { RouteContext } from '../../../src/app/routes/types';
import { ThemeProvider } from '../../../src/app/theme';
import { AccountSessionProvider, type AccountActions, type AccountSnapshot } from '../../../src/features/account';
import type { DeviceApis } from '../../../src/features/settings';
import type { ProviderAccountsApi } from '../../../src/features/model';
import type { GuiRoute } from '../../../src/state/routes';
import { expectUnavailableToast, renderWithNotifications } from '../../support/notify-harness';

type SettingsRoute = Extract<GuiRoute, { page: 'settings' }>;

interface MountOptions {
  readonly accountActions: AccountActions;
  readonly authenticated: boolean;
  readonly hasDeviceRead?: boolean;
  readonly hasProviders?: boolean;
  readonly providerApi?: ProviderAccountsApi;
  readonly route?: SettingsRoute;
  readonly agentPorts?: unknown;
}

function mountSettings({
  accountActions,
  authenticated,
  agentPorts,
  hasDeviceRead = true,
  hasProviders = true,
  providerApi,
  route = { page: 'settings' },
}: MountOptions) {
  const navigate = vi.fn();
  const device: DeviceApis = hasDeviceRead
    ? {
        devices: vi.fn(async () => [
          {
            deviceId: 'dev-local',
            name: 'workstation',
            current: true,
            agentCount: 0,
            lastSeenAtMs: null,
            platform: 'macos' as const,
            presence: 'online' as const,
            startedAtMs: null,
            version: '1.0.0',
          },
        ]),
        status: vi.fn(async () => ({ phase: 'serving' as const, running: true as const, version: '1.0.0' })),
      }
    : {};
  const providers = providerApi ?? (hasProviders ? ({ list: vi.fn() } as unknown) : undefined);
  const ctx = {
    shell: {
      navigate,
      openPanel: vi.fn(),
      openPopover: vi.fn(),
      closePopover: vi.fn(),
      backToChat: vi.fn(),
      compact: false,
      notify: vi.fn(),
      toast: vi.fn(),
    },
    capabilities: { account: accountActions },
    ports: { device, providers, agentPorts, platforms: {}, profile: {}, avatar: {} },
    canCall: () => false,
    authenticated,
    route,
  } as unknown as RouteContext & { readonly route: SettingsRoute };
  const page = deviceModule.pages.settings;
  if (!page) throw new Error('settings page not registered');
  renderWithNotifications(
    <ThemeProvider>
      <AccountSessionProvider actions={accountActions}>
        {page(ctx as never)}
      </AccountSessionProvider>
    </ThemeProvider>,
  );
  return { navigate };
}

function snapshotOf(account: AccountSnapshot['account'], device: AccountSnapshot['device']): AccountSnapshot {
  return { account, device };
}

function setupTools(service: 'running' | 'stopped' = 'running', automatic = true) {
  const list = vi.fn<ProviderAccountsApi['list']>().mockResolvedValue([]);
  const importKey = vi.fn(async () => undefined);
  const beginLogin = vi.fn(async () => ({
    operationId: 'test-flow', state: 'waiting' as const, userCode: 'TEST', verificationUrl: null,
  }));
  const missing = new Set<string>();
  const inspect = vi.fn(async ({ tool }: { tool: 'pi' | 'codex' | 'claude' | 'agy' | 'magpie' }) => ({
    tool, state: missing.has(tool) ? 'missing' as const : 'installed' as const,
    compatibility: 'supported' as const, platform: 'Linux/x86_64', version: missing.has(tool) ? '' : '1.3.0',
    service: tool === 'magpie' ? service : 'on-demand' as const, automatic: automatic && tool === 'magpie',
  }));
  const flow = { operationId: 'task', phase: 'downloading' as const, received: 50, total: 100, reason: '' as const };
  const install = vi.fn<NonNullable<NonNullable<ProviderAccountsApi['tools']>['install']>>(async () => flow);
  const cancel = vi.fn(async () => ({ ...flow, phase: 'canceled' as const }));
  const operation = vi.fn(async () => flow);
  const providerApi: ProviderAccountsApi = {
    list, importKey, beginLogin, tools: { inspect, install, operation, cancel },
    catalog: async () => ({
      capabilities: [],
      choices: [
        { provider: 'openai', label: 'OpenAI', kind: 'api-key' },
        { provider: 'deepseek', label: 'DeepSeek', kind: 'api-key' },
        { provider: 'codex', label: 'Codex', kind: 'subscription' },
        { provider: 'claude', label: 'Claude', kind: 'subscription' },
        { provider: 'antigravity', label: 'Google', kind: 'subscription' },
      ],
    }),
  };
  const { navigate } = mountSettings({
    authenticated: true, providerApi, agentPorts: { edit: { list: async () => [] }, model: {} },
    accountActions: {
      getAccountState: async () => snapshotOf({ status: 'authenticated', owner: 'alice' }, { status: 'ready' }),
    },
  });
  return { user: userEvent.setup(), missing, inspect, install, operation, cancel, importKey, beginLogin, list, navigate };
}

describe('device dependencies and first-use provider authorization', () => {
  it('enters AI and tools independently from current device and preserves the return path', async () => {
    const { user, inspect, missing, list, navigate } = setupTools('running', false);
    const group = await screen.findByRole('region', { name: '当前设备' });
    expect(inspect).not.toHaveBeenCalled();
    await user.click(within(group).getByRole('button', { name: /接入 AI/ }));
    expect(await screen.findByText('还没有接入 AI 引擎')).toBeVisible();
    expect(inspect).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: '添加' }));
    expect(await screen.findByRole('heading', { name: '添加 AI 引擎' })).toBeVisible();
    await user.click(screen.getByRole('radio', { name: 'Pi' }));
    await user.click(screen.getByRole('radio', { name: '账号登录' }));
    await user.click(await screen.findByRole('radio', { name: 'Anthropic' }));
    expect(await screen.findByRole('button', { name: '使用 Anthropic 账号登录' })).toBeVisible();
    await user.click(screen.getByRole('button', { name: '返回接入 AI' }));
    await user.click(screen.getByRole('button', { name: '返回用户设置' }));
    missing.add('pi');
    list.mockClear();
    await user.click(screen.getByRole('button', { name: /第三方依赖.*按需检测/ }));
    expect(await screen.findByText('未安装')).toBeVisible();
    expect(screen.getByRole('heading', { name: '模型网关' })).toBeVisible();
    await user.click(screen.getByRole('button', { name: '返回用户设置' }));
    expect(screen.getByRole('button', { name: /第三方依赖.*4 项已安装/ })).toBeVisible();
    expect(list).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  it('shows only confirmed member bindings and distinguishes partial reads from an empty list', async () => {
    const inspect = vi.fn();
    const accountActions: AccountActions = {
      getAccountState: async () => snapshotOf({ status: 'authenticated', owner: 'alice' }, { status: 'ready' }),
    };
    const list = vi.fn(async () => [{ agentId: 'local', displayName: 'Code' }]);
    const readMember = vi.fn(async ({ member }) => ({
      agentId: 'local', member, cell: { intentMatches: member !== 'stale', revision: 7 },
      binding: { configuration: { harness: member === 'stale' ? 'claude' : 'pi', model: 'example' } },
    }));
    mountSettings({ authenticated: true, accountActions, providerApi: { list: vi.fn(), tools: { inspect } },
      agentPorts: { edit: { list, cellGet: async () => ({ cell: { revision: 7, members: [
        { role: 'harness', ref: 'worker' }, { role: 'harness', ref: 'stale' }, { role: 'adapter', ref: 'other' },
      ] } }) }, model: { readMember } },
    });
    const group = await screen.findByRole('region', { name: '当前设备' });
    await userEvent.click(within(group).getByRole('button', { name: /接入 AI/ }));
    expect(await screen.findByText(/部分绑定尚未确认/)).toBeVisible();
    expect(screen.queryByText('Claude Code')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: /Pi/ }));
    expect(screen.getByText(/Code.*worker/)).toBeVisible();
    expect(screen.getByText('example')).toBeVisible();
    expect(readMember).toHaveBeenCalledTimes(2);
    expect(inspect).not.toHaveBeenCalled();
  });

  it('keeps Pi and Anthropic selected when both programs are missing and one recheck fails', async () => {
    const { user, missing, list, beginLogin } = setupTools('running', false);
    missing.add('magpie');
    missing.add('pi');
    await user.click(await screen.findByRole('radio', { name: 'Pi' }));
    await user.click(screen.getByRole('radio', { name: '账号登录' }));
    await user.click(screen.getByRole('button', { name: '接入 AI' }));
    const select = await screen.findByRole('combobox', { name: '模型服务商' });
    window.HTMLElement.prototype.scrollIntoView ??= () => {};
    fireEvent.keyDown(select, { key: 'Enter' });
    fireEvent.keyDown(await screen.findByRole('option', { name: /Anthropic/ }), { key: 'Enter' });
    expect(list).not.toHaveBeenCalled();
    expect(screen.getAllByText('未安装')).toHaveLength(2);
    await user.click(screen.getAllByRole('button', { name: '查看安装指引' })[1]);
    missing.delete('magpie');
    await user.click(screen.getByRole('button', { name: '我已安装，重新检测' }));
    await waitFor(() => expect(screen.getAllByText('未安装')).toHaveLength(1));
    expect(screen.getByText(/将 pi 加入/)).toBeVisible();
    missing.clear();
    await user.click(screen.getByRole('button', { name: '我已安装，重新检测' }));
    expect(await screen.findByRole('button', { name: '使用 Anthropic 账号登录' })).toBeEnabled();
    expect(screen.queryByText(/将 pi 加入/)).toBeNull();
    expect(beginLogin).not.toHaveBeenCalled();
  });

  it('retains the provider chosen from a live catalog if Magpie is missing on recheck', async () => {
    const { user, missing, beginLogin } = setupTools('running', false);
    missing.add('pi');
    const group = await screen.findByRole('region', { name: '当前设备' });
    await user.click(within(group).getByRole('button', { name: /接入 AI/ }));
    await user.click(await screen.findByRole('button', { name: '添加' }));
    await user.click(screen.getByRole('radio', { name: 'Pi' }));
    await user.click(screen.getByRole('radio', { name: '账号登录' }));
    await user.click(await screen.findByRole('radio', { name: 'Anthropic' }));
    missing.add('magpie');
    await user.click(screen.getByRole('button', { name: '我已安装，重新检测' }));
    await waitFor(() => expect(screen.getAllByText('未安装')).toHaveLength(2));
    expect(screen.getByRole('radio', { name: 'Anthropic' })).toBeChecked();
    missing.clear();
    await user.click(screen.getByRole('button', { name: '我已安装，重新检测' }));
    expect(await screen.findByRole('button', { name: '使用 Anthropic 账号登录' })).toBeEnabled();
    expect(beginLogin).not.toHaveBeenCalled();
  });

  it('opens installed versions without registering services or reading credentials', async () => {
    const { user, list } = setupTools();
    await user.click(await screen.findByRole('button', { name: '第三方依赖' }));
    await user.click(await screen.findByRole('button', { name: '查看 Magpie 版本' }));
    expect(screen.getByText(/当前版本 · 1.3.0/)).toBeVisible();
    expect(list).not.toHaveBeenCalled();
  });

  it('defers probes and writes, rechecks missing tools, reads back enabled keys and stays on settings', async () => {
    const { user, inspect, missing, importKey, list, navigate } = setupTools();
    missing.add('pi');
    await user.click(await screen.findByRole('radio', { name: 'Pi' }));
    expect(inspect).not.toHaveBeenCalled();
    expect(list).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: '接入 AI' }));
    expect(await screen.findByText('还需安装')).toBeVisible();
    expect(screen.queryByLabelText('API Key')).toBeNull();
    await user.click(screen.getByRole('button', { name: '我已安装，重新检测' }));
    expect(await screen.findByText('还需安装')).toBeVisible();
    missing.clear();
    await user.click(await screen.findByRole('button', { name: '我已安装，重新检测' }));
    const field = await screen.findByLabelText('API Key');
    expect(screen.getByRole('radio', { name: 'Pi' })).toBeChecked();
    expect(screen.getByRole('combobox', { name: '模型服务商' })).toHaveTextContent('OpenAI');
    await user.type(field, 'sample-value');
    list.mockResolvedValue([{ provider: 'openai', enabled: true, accounts: [], keys: [{ keyId: 'k', enabled: true }] }]);
    await user.click(screen.getByRole('button', { name: '保存 API Key' }));
    expect(field).toHaveValue('');
    expect(importKey).toHaveBeenCalledWith({ provider: 'openai', secret: 'sample-value', createOnly: true });
    expect(await screen.findByText(/OpenAI.*密钥已启用/)).toBeVisible();
    expect(screen.queryByText(/已接入/)).toBeNull();
    expect(navigate).not.toHaveBeenCalled();
  });

  it('does not require a gateway for native Antigravity', async () => {
    const { user, inspect, list, missing } = setupTools();
    missing.add('magpie');
    await user.click(await screen.findByRole('radio', { name: 'Antigravity' }));
    await user.click(screen.getByRole('button', { name: '接入 AI' }));
    expect(await screen.findByText(/原生 Google 登录/)).toBeVisible();
    expect(inspect).toHaveBeenCalledTimes(1);
    expect(inspect).toHaveBeenCalledWith({ tool: 'agy' });
    expect(list).not.toHaveBeenCalled();
  });

  it('retains the chosen provider across a manual engine check without collecting a key early', async () => {
    const { user, missing, importKey } = setupTools();
    missing.add('claude');
    await user.click(await screen.findByRole('radio', { name: 'Claude Code' }));
    await user.click(screen.getByRole('button', { name: '接入 AI' }));
    const select = await screen.findByRole('combobox', { name: '模型服务商' });
    window.HTMLElement.prototype.scrollIntoView ??= () => {};
    fireEvent.keyDown(select, { key: 'Enter' });
    fireEvent.keyDown(await screen.findByRole('option', { name: /DeepSeek/ }), { key: 'Enter' });
    expect(screen.queryByLabelText('API Key')).toBeNull();
    await user.click(screen.getByRole('button', { name: '查看安装指引' }));
    missing.clear();
    await user.click(screen.getByRole('button', { name: '我已安装，重新检测' }));
    expect(await screen.findByLabelText('API Key')).toBeVisible();
    expect(screen.getByRole('combobox', { name: '模型服务商' })).toHaveTextContent('DeepSeek');
    expect(importKey).not.toHaveBeenCalled();
  });

  it('keeps service registration separate from device inspection', async () => {
    const { user, list, install } = setupTools('stopped');
    await user.click(await screen.findByRole('button', { name: '接入 AI' }));
    const approve = await screen.findByRole('button', { name: '允许并读取服务商' });
    expect(list).not.toHaveBeenCalled();
    expect(install).not.toHaveBeenCalled();
    await user.click(approve);
    expect(await screen.findByLabelText('API Key')).toBeVisible();
    expect(list).toHaveBeenCalledOnce();
  });

  it.each([['Codex', 'codex'], ['Claude Code', 'claude'], ['Pi', 'codex'], ['Antigravity', 'antigravity']])(
    'uses an advertised subscription for %s and never equates waiting with authorization', async (engine, provider) => {
      const { user, beginLogin, importKey } = setupTools();
      await user.click(await screen.findByRole('radio', { name: engine }));
      await user.click(screen.getByRole('radio', { name: '账号登录' }));
      await user.click(screen.getByRole('button', { name: '接入 AI' }));
      if (engine === 'Antigravity') await user.click(await screen.findByRole('button', { name: '另行授权 Magpie' }));
      await user.click(await screen.findByRole('button', { name: /使用.+账号登录/ }));
      expect(beginLogin).toHaveBeenCalledWith(provider);
      expect(screen.queryByLabelText('API Key')).toBeNull();
      expect(screen.queryByText(/已接入/)).toBeNull();
      expect(importKey).not.toHaveBeenCalled();
    },
  );

  it('keeps an unapproved asset on the manual guide and recheck path', async () => {
    const { user, missing, install, list } = setupTools('running', false);
    missing.add('magpie');
    await user.click(await screen.findByRole('button', { name: '第三方依赖' }));
    const guides = await screen.findAllByRole('button', { name: '查看安装指引' });
    expect(screen.queryByRole('button', { name: '自动安装' })).toBeNull();
    await user.click(guides[0]);
    expect(await screen.findByText(/将 magpie 加入/)).toBeVisible();
    missing.delete('magpie');
    await user.click(screen.getByRole('button', { name: '我已安装，重新检测' }));
    await waitFor(() => expect(screen.queryByText('未安装')).toBeNull());
    expect(install).not.toHaveBeenCalled();
    expect(list).not.toHaveBeenCalled();
  });

  it.each(['install', 'operation', 'cancel'])('rechecks after a lost %s receipt without replaying writes', async (lost) => {
    const { user, missing, inspect, install, operation, cancel, list } = setupTools();
    missing.add('magpie');
    if (lost === 'install') install.mockRejectedValueOnce(new Error('lost'));
    if (lost === 'cancel') cancel.mockRejectedValueOnce(new Error('lost'));
    operation.mockRejectedValue(new Error('expired'));
    await user.click(await screen.findByRole('button', { name: '第三方依赖' }));
    await user.click(await screen.findByRole('button', { name: '自动安装' }));
    const before = inspect.mock.calls.length;
    await user.click(screen.getByRole('button', { name: '确认下载安装' }));
    if (lost === 'cancel') await user.click(await screen.findByRole('button', { name: '取消安装' }));
    await waitFor(() => expect(inspect.mock.calls.length).toBeGreaterThan(before), { timeout: 3000 });
    expect(operation).toHaveBeenCalledTimes(lost === 'install' ? 0 : 1);
    if (lost !== 'install') expect(operation).toHaveBeenCalledWith({ operationId: 'task' });
    expect(install).toHaveBeenCalledTimes(1);
    expect(cancel).toHaveBeenCalledTimes(lost === 'cancel' ? 1 : 0);
    expect(list).not.toHaveBeenCalled();
    expect(await screen.findByRole('button', { name: '自动安装' })).toBeEnabled();
  });

  it('rechecks a failed installation before offering another approval when a tool appeared', async () => {
    const { user, missing, inspect, install } = setupTools();
    missing.add('magpie');
    install.mockResolvedValueOnce({
      phase: 'failed', reason: 'destination', operationId: 'task', received: 0, total: 0,
    });
    await user.click(await screen.findByRole('button', { name: '第三方依赖' }));
    await user.click(await screen.findByRole('button', { name: '自动安装' }));
    const before = inspect.mock.calls.length;
    missing.delete('magpie');
    await user.click(screen.getByRole('button', { name: '确认下载安装' }));
    await waitFor(() => expect(inspect.mock.calls.length).toBeGreaterThan(before));
    expect(screen.queryByRole('button', { name: '重试安装' })).toBeNull();
    expect(screen.queryByRole('button', { name: '自动安装' })).toBeNull();
    expect(install).toHaveBeenCalledOnce();
  });

  it('requires approval and projects actual bytes and cancellation without starting a provider', async () => {
    const { user, missing, install, cancel, list } = setupTools();
    missing.add('magpie');
    await user.click(await screen.findByRole('button', { name: '第三方依赖' }));
    await user.click(await screen.findByRole('button', { name: '自动安装' }));
    expect(install).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: '确认下载安装' }));
    expect(await screen.findByRole('progressbar')).toHaveAttribute('value', '50');
    await user.click(screen.getByRole('button', { name: '取消安装' }));
    expect(cancel).toHaveBeenCalledWith({ operationId: 'task' });
    expect(await screen.findByText(/已取消安装/)).toBeVisible();
    expect(list).not.toHaveBeenCalled();
  });
});

describe('first-use onboarding in settings (F01-F04 / B01-B03)', () => {
  it('shows setup progress on confirmed signed-out settings without hiding the sign-in flow', async () => {
    mountSettings({
      authenticated: false,
      accountActions: {
        getAccountState: vi.fn(async () => snapshotOf({ status: 'unauthenticated' }, { status: 'not-ready' })),
        authenticateAccount: vi.fn(),
      },
    });

    const stepper = await screen.findByRole('navigation', { name: '首次设置进度' });
    expect(stepper.querySelector('[aria-current="step"]')).toHaveTextContent('账号登录');
    expect(screen.getByRole('button', { name: '登录 mobe' })).toBeEnabled();
  });

  it('does not fabricate setup progress when account status is unconfirmed or refused', async () => {
    mountSettings({
      authenticated: false,
      accountActions: {
        getAccountState: vi.fn(async () =>
          snapshotOf(
            { status: 'unavailable', refusal: { code: 'METHOD_NOT_FOUND', source: 'onboarding.status' } },
            { status: 'unknown', message: '设备状态尚未确认。' },
          ),
        ),
        authenticateAccount: vi.fn(),
      },
    });

    await waitFor(() => expect(screen.getByRole('button', { name: '登录 mobe' })).toBeEnabled());
    expect(screen.queryByRole('navigation', { name: '首次设置进度' })).toBeNull();
  });

  it('tracks real device readiness (not-ready -> initialize) without faking engine readiness', async () => {
    const user = userEvent.setup();
    let ready = false;
    const getAccountState = vi.fn(async () =>
      snapshotOf(
        { status: 'authenticated', owner: 'alice@example.invalid' },
        ready ? { status: 'ready' } : { status: 'not-ready', message: '设备尚未完成初始化。' },
      ),
    );
    const initializeDevice = vi.fn(async () => {
      ready = true;
      return { status: 'ready' as const };
    });

    mountSettings({
      authenticated: true,
      accountActions: { getAccountState, initializeDevice },
    });

    expect(await screen.findByText('设备准备未完成')).toBeInTheDocument();
    expect(screen.getByText('设备尚未完成初始化。')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '为 mobe 配置 AI 引擎' })).toBeNull();

    await user.click(screen.getByRole('button', { name: '准备当前设备' }));

    expect(initializeDevice).toHaveBeenCalledTimes(1);
    expect(await screen.findByRole('heading', { name: '为 mobe 配置 AI 引擎' })).toBeInTheDocument();
    const stepper = screen.getByRole('navigation', { name: '首次设置进度' });
    expect(stepper.querySelector('[aria-current="step"]')).toHaveTextContent('接入引擎');
  });

  it('checks read-only state and never resends device write when device readiness is unknown (B01)', async () => {
    const user = userEvent.setup();
    const getAccountState = vi.fn(async () =>
      snapshotOf(
        { status: 'authenticated', owner: 'alice@example.invalid' },
        { status: 'unknown', message: '初始化结果尚未确认，请刷新状态。' },
      ),
    );
    const initializeDevice = vi.fn();

    mountSettings({
      authenticated: true,
      accountActions: { getAccountState, initializeDevice },
    });

    expect(await screen.findByText('初始化结果尚未确认，请刷新状态。')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '准备当前设备' })).toBeNull();

    await user.click(screen.getByRole('button', { name: '核对设备状态' }));
    await waitFor(() => expect(getAccountState).toHaveBeenCalledTimes(2));
    expect(initializeDevice).not.toHaveBeenCalled();
  });

  it('offers four harnesses, account vs API key, real provider-keys navigation, and missing assistant warning (F04 / B02)', async () => {
    const user = userEvent.setup();
    const { navigate } = mountSettings({
      authenticated: true,
      hasDeviceRead: true,
      hasProviders: true,
      accountActions: {
        getAccountState: vi.fn(async () =>
          snapshotOf({ status: 'authenticated', owner: 'alice@example.invalid' }, { status: 'ready' }),
        ),
      },
    });

    expect(await screen.findByRole('heading', { name: '为 mobe 配置 AI 引擎' })).toBeInTheDocument();

    const harnessGroup = screen.getByRole('radiogroup', { name: 'AI 引擎' });
    for (const label of ['Codex', 'Claude Code', 'Pi', 'Antigravity']) {
      expect(within(harnessGroup).getByRole('radio', { name: label })).toBeInTheDocument();
    }

    const modeGroup = screen.getByRole('radiogroup', { name: '授权方式' });
    expect(within(modeGroup).getByRole('radio', { name: 'API key' })).toBeChecked();
    expect(within(modeGroup).getByRole('radio', { name: '账号登录' })).not.toBeChecked();

    await user.click(within(harnessGroup).getByRole('radio', { name: 'Claude Code' }));
    await user.click(within(modeGroup).getByRole('radio', { name: '账号登录' }));
    expect(within(harnessGroup).getByRole('radio', { name: 'Claude Code' })).toBeChecked();
    expect(within(modeGroup).getByRole('radio', { name: '账号登录' })).toBeChecked();

    expect(screen.queryByLabelText(/API 密钥|登录文件/)).toBeNull();
    expect(screen.queryByRole('button', { name: /示例/ })).toBeNull();

    await user.click(screen.getByRole('button', { name: '选择供应商登录' }));
    expect(navigate).toHaveBeenCalledWith({ page: 'device', section: 'provider-keys', providerSetup: 'subscription' });

    await user.click(screen.getByRole('button', { name: '开始与 mobe 对话' }));
    expectUnavailableToast('启动内置 mobe 助手暂不可用。');
  });

  it('warns via useNotifyUnavailable when provider-keys port is unavailable after sign-in', async () => {
    const user = userEvent.setup();
    const { navigate } = mountSettings({
      authenticated: true,
      hasDeviceRead: true,
      hasProviders: false,
      accountActions: {
        getAccountState: vi.fn(async () =>
          snapshotOf({ status: 'authenticated', owner: 'alice@example.invalid' }, { status: 'ready' }),
        ),
      },
    });

    await user.click(await screen.findByRole('button', { name: '选择供应商并添加密钥' }));
    expect(navigate).not.toHaveBeenCalled();
    expectUnavailableToast('配置模型服务商 Key暂不可用。');
  });

  it('shows 3-step Pi guide with official link references, returns to Pi on 使用 Pi, and preserves choice on Escape (F03 / B03)', async () => {
    const user = userEvent.setup();
    mountSettings({
      authenticated: true,
      accountActions: {
        getAccountState: vi.fn(async () =>
          snapshotOf({ status: 'authenticated', owner: 'alice@example.invalid' }, { status: 'ready' }),
        ),
      },
    });

    await screen.findByRole('heading', { name: '为 mobe 配置 AI 引擎' });
    const harnessGroup = screen.getByRole('radiogroup', { name: 'AI 引擎' });
    const modeGroup = screen.getByRole('radiogroup', { name: '授权方式' });

    await user.click(within(harnessGroup).getByRole('radio', { name: 'Antigravity' }));
    await user.click(within(modeGroup).getByRole('radio', { name: '账号登录' }));

    const trigger = screen.getByRole('button', { name: '我还没有这些引擎' });
    await user.click(trigger);

    const dialog = await screen.findByRole('dialog', { name: '准备 Pi' });
    expect(within(dialog).getAllByRole('listitem')).toHaveLength(3);
    expect(dialog).toHaveTextContent('pi.dev');
    expect(dialog).toHaveTextContent('docs.pi.dev/latest/quickstart');
    expect(dialog).toHaveTextContent('/login');

    await user.click(within(dialog).getByRole('button', { name: 'Pi 官网' }));
    expectUnavailableToast('打开 Pi 官网暂不可用。');
    await user.click(within(dialog).getByRole('button', { name: '安装指南' }));
    const warningToasts = Array.from(document.querySelectorAll('.toast.toast-warning .toast-text')).map(
      (node) => node.textContent,
    );
    expect(warningToasts).toContain('打开 Pi 官网暂不可用。');
    expect(warningToasts).toContain('打开安装指南暂不可用。');

    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '准备 Pi' })).toBeNull());
    expect(within(harnessGroup).getByRole('radio', { name: 'Antigravity' })).toBeChecked();
    expect(within(modeGroup).getByRole('radio', { name: '账号登录' })).toBeChecked();
    expect(trigger).toHaveFocus();

    await user.click(trigger);
    const reopened = await screen.findByRole('dialog', { name: '准备 Pi' });
    await user.click(within(reopened).getByRole('button', { name: '使用 Pi' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '准备 Pi' })).toBeNull());
    expect(within(harnessGroup).getByRole('radio', { name: 'Pi' })).toBeChecked();
    expect(within(modeGroup).getByRole('radio', { name: '账号登录' })).toBeChecked();
  });

  it('lets signed-in users step back from engine setup to inspect device readiness (B01)', async () => {
    const user = userEvent.setup();
    mountSettings({
      authenticated: true,
      accountActions: {
        getAccountState: vi.fn(async () =>
          snapshotOf({ status: 'authenticated', owner: 'alice@example.invalid' }, { status: 'ready' }),
        ),
      },
    });

    await screen.findByRole('heading', { name: '为 mobe 配置 AI 引擎' });
    await user.click(screen.getByRole('button', { name: '返回上一步' }));
    expect(screen.getByText('当前设备已就绪')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: '继续配置 AI 引擎' }));
    expect(screen.getByRole('heading', { name: '为 mobe 配置 AI 引擎' })).toBeInTheDocument();
  });

  it('shows ErrorState and retries when device preparation fails', async () => {
    const user = userEvent.setup();
    const initializeDevice = vi.fn(async () => ({ status: 'failed' as const, message: '设备登记失败，请重试。', retryable: true }));
    mountSettings({
      authenticated: true,
      accountActions: {
        getAccountState: vi.fn(async () =>
          snapshotOf(
            { status: 'authenticated', owner: 'alice@example.invalid' },
            { status: 'failed', message: '设备登记失败，请重试。', retryable: true },
          ),
        ),
        initializeDevice,
      },
    });

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('设备准备未完成');
    expect(alert).toHaveTextContent('设备登记失败，请重试。');
    await user.click(within(alert).getByRole('button', { name: '重试' }));
    expect(initializeDevice).toHaveBeenCalledTimes(1);
  });

  it('offers the same two Pi documentation links supplied by the shared entry document', () => {
    const source = readFileSync(resolve(import.meta.dirname, '../../../index.html'), 'utf8');
    const metadata = new DOMParser().parseFromString(source, 'text/html');
    const links = [...metadata.head.querySelectorAll<HTMLLinkElement>('link[rel="help"][id^="pi-"]')];
    const tools = [...metadata.head.querySelectorAll<HTMLLinkElement>('link[rel="help"][id^="tool-"]')];
    expect(tools.map(link => [link.id, new URL(link.href).origin])).toEqual([
      ['tool-magpie', 'https://usemagpie.ai'], ['tool-codex', 'https://github.com'],
      ['tool-claude', 'https://code.claude.com'], ['tool-pi', 'https://pi.dev'],
      ['tool-agy', 'https://antigravity.google'],
    ]);
    expect(links.map(link => new URL(link.href).host)).toEqual(['pi.dev', 'docs.pi.dev']);
    document.head.append(...links);
    try {
      renderWithNotifications(<PiGuideDialog open onClose={vi.fn()} onUsePi={vi.fn()} />);
      expect(screen.getByRole('link', { name: 'Pi 官网' })).toHaveAttribute('href', links[0]?.href);
      expect(screen.getByRole('link', { name: '安装指南' })).toHaveAttribute('href', links[1]?.href);
    } finally {
      links.forEach(link => link.remove());
    }
  });

  it('renders safe external anchors in PiGuideDialog only for validated https URLs', async () => {
    renderWithNotifications(
      <PiGuideDialog
        open
        onClose={vi.fn()}
        onUsePi={vi.fn()}
        externalLinks={{
          piHome: 'https://pi.example.invalid/',
          piQuickstart: 'javascript:alert(1)',
        }}
      />,
    );

    const dialog = await screen.findByRole('dialog', { name: '准备 Pi' });
    const homeLink = within(dialog).getByRole('link', { name: 'Pi 官网' });
    expect(homeLink).toHaveAttribute('href', 'https://pi.example.invalid/');
    expect(homeLink).toHaveAttribute('target', '_blank');
    expect(homeLink).toHaveAttribute('rel', 'noopener noreferrer');
    expect(within(dialog).queryByRole('link', { name: '安装指南' })).toBeNull();
    expect(within(dialog).getByRole('button', { name: '安装指南' })).toBeInTheDocument();
  });

  it('connects LoginRequiredPage welcome transition into real App settings sign-in and ready engine guidance', async () => {
    const user = userEvent.setup();
    let authenticated = false;
    const accountActions: AccountActions = {
      getAccountState: vi.fn(async () =>
        authenticated
          ? snapshotOf({ status: 'authenticated', owner: 'alice@example.invalid' }, { status: 'ready' })
          : snapshotOf({ status: 'unauthenticated' }, { status: 'not-ready' }),
      ),
      authenticateAccount: vi.fn(async () => {
        authenticated = true;
        return { status: 'authenticated' as const, owner: 'alice@example.invalid' };
      }),
    };

    renderWithNotifications(<App capabilities={{ account: accountActions }} />);

    expect(await screen.findByRole('heading', { name: '你好，我是 mobe' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '立即加入' }));
    expect(screen.getByRole('heading', { name: '登录 mobe 账号' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '去登录' }));

    await user.click(await screen.findByRole('button', { name: '登录 mobe' }));
    expect(await screen.findByRole('heading', { name: '为 mobe 配置 AI 引擎' })).toBeInTheDocument();
  });
});
