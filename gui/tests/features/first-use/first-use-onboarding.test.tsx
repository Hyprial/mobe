/**
 * Behavior tests for DEV-UI-06 #522 F01-F04 and B01-B03 first-use onboarding
 * through the real SettingsPageRoute (deviceModule) and first-use components.
 */
import { resolve } from 'node:path';
import { readFileSync } from 'node:fs';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { App } from '../../../src/App';
import { PiGuideDialog } from '../../../src/app/first-use';
import { deviceModule } from '../../../src/app/routes/device';
import type { RouteContext } from '../../../src/app/routes/types';
import { ThemeProvider } from '../../../src/app/theme';
import { AccountSessionProvider, type AccountActions, type AccountSnapshot } from '../../../src/features/account';
import type { DeviceApis } from '../../../src/features/settings';
import { ProviderRequestError, type ProviderAccountsApi } from '../../../src/features/model';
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
  it('F16.01 #3452 opens 接入 AI and 第三方依赖 from 本机 without reading accounts on the landing page', async () => {
    const { user, inspect, missing, list, navigate } = setupTools('running', false);
    const group = await screen.findByRole('region', { name: '本机' });
    expect(inspect).not.toHaveBeenCalled();
    expect(list).not.toHaveBeenCalled();
    expect(screen.queryByText(/AI 引擎/)).toBeNull();
    expect(within(group).getByText('接入 AI')).toBeVisible();
    await user.click(within(group).getByRole('button', { name: /接入 AI.*本机模型账号/ }));
    expect(await screen.findByRole('heading', { name: '本机模型账号', level: 1 })).toBeVisible();
    expect(await screen.findByText('还没有本机模型账号')).toBeVisible();
    expect(list).toHaveBeenCalledTimes(1);
    expect(inspect.mock.calls.map(([params]) => params.tool)).toEqual(['magpie']);
    expect(inspect).toHaveBeenCalledBefore(list);
    expect(document.body).not.toHaveTextContent(/AI 引擎|接入 AI|已接入/);
    await user.click(screen.getByRole('button', { name: '添加' }));
    const dialog = await screen.findByRole('dialog', { name: '选择模型服务商' });
    expect(within(dialog).queryByRole('radio', { name: /Codex|Claude Code|Pi|Antigravity/ })).toBeNull();
    expect(within(dialog).getByRole('region', { name: '账号登录' })).toBeVisible();
    await user.click(within(dialog).getByRole('button', { name: '取消' }));
    await user.click(screen.getByRole('button', { name: '返回用户设置' }));
    missing.add('pi');
    list.mockClear();
    await user.click(screen.getByRole('button', { name: /第三方依赖.*按需检测/ }));
    expect(await screen.findByText('未安装')).toBeVisible();
    expect(screen.getByRole('heading', { name: '模型网关' })).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Harness' })).toBeVisible();
    await user.click(screen.getByRole('button', { name: '返回用户设置' }));
    expect(screen.getByRole('button', { name: /第三方依赖.*4 项已安装/ })).toBeVisible();
    expect(list).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  it('reports an unreachable gateway on 本机模型账号 with 重新检查 instead of an empty list', async () => {
    const { user, list } = setupTools();
    list.mockRejectedValueOnce(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'not-dispatched'));
    const group = await screen.findByRole('region', { name: '本机' });
    await user.click(within(group).getByRole('button', { name: /本机模型账号/ }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('模型网关 Magpie 没有响应');
    expect(screen.queryByText('还没有本机模型账号')).toBeNull();
    await user.click(within(alert).getByRole('button', { name: '重新检查' }));
    expect(await screen.findByText('还没有本机模型账号')).toBeVisible();
  });

  it('opens installed versions without registering services or reading credentials', async () => {
    const { user, list } = setupTools();
    await user.click(await screen.findByRole('button', { name: '第三方依赖' }));
    await user.click(await screen.findByRole('button', { name: '查看 Magpie 版本' }));
    expect(screen.getByText((_, node) => node?.tagName === 'P' && /当前版本 · 1\.3\.0/.test(node.textContent ?? ''))).toBeVisible();
    expect(list).not.toHaveBeenCalled();
  });

  it('adds local model accounts inline on the first-use card, provider first, and reads them only on request', async () => {
    const { user, list, importKey, beginLogin, navigate } = setupTools();
    expect(await screen.findByRole('heading', { name: '本机模型账号', level: 3 })).toBeVisible();
    expect(screen.queryByRole('radiogroup')).toBeNull();
    expect(within(screen.getByRole('region', { name: '首次设置' })).queryByText(/为 mobe 配置|AI 引擎|接入 AI/)).toBeNull();
    expect(list).not.toHaveBeenCalled();
    const card = screen.getByRole('region', { name: '首次设置' });
    await user.click(within(card).getByRole('button', { name: '添加本机模型账号' }));
    expect(await within(card).findByText('还没有本机模型账号')).toBeVisible();
    expect(list).toHaveBeenCalled();
    await user.click(within(card).getByRole('button', { name: '添加' }));
    expect(await screen.findByRole('dialog', { name: '选择模型服务商' })).toBeVisible();
    expect(importKey).not.toHaveBeenCalled();
    expect(beginLogin).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  it('keeps an unapproved asset on the manual guide and recheck path', async () => {
    const { user, missing, install, list } = setupTools('running', false);
    missing.add('magpie');
    await user.click(await screen.findByRole('button', { name: '第三方依赖' }));
    const guides = await screen.findAllByRole('button', { name: '查看安装指引' });
    expect(screen.queryByRole('button', { name: '自动安装' })).toBeNull();
    await user.click(guides[0]);
    expect(await screen.findByText(
      '按官方指引安装后，回到这里点「重新检查」。如果仍显示未安装，请重启 mobe 后台再试：在设备页点「重启 daemon」。',
    )).toBeVisible();
    expect(document.body).not.toHaveTextContent('PATH');
    missing.delete('magpie');
    await user.click(screen.getByRole('button', { name: '我已安装，重新检查' }));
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

  it('keeps the reason of a refused destination until the user asks to check again', async () => {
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
    expect(await screen.findByText(/请检查该目录的权限/)).toBeVisible();
    expect(inspect).toHaveBeenCalledTimes(before);
    await user.click(screen.getByRole('button', { name: '我已安装，重新检查' }));
    await waitFor(() => expect(inspect.mock.calls.length).toBeGreaterThan(before));
    await waitFor(() => expect(screen.queryByRole('button', { name: '重试安装' })).toBeNull());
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

  it('tracks real device readiness (not-ready -> initialize) without faking account readiness', async () => {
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
    expect(screen.queryByRole('heading', { name: '本机模型账号' })).toBeNull();

    await user.click(screen.getByRole('button', { name: '准备当前设备' }));

    expect(initializeDevice).toHaveBeenCalledTimes(1);
    expect(await screen.findByRole('heading', { name: '本机模型账号' })).toBeInTheDocument();
    const stepper = screen.getByRole('navigation', { name: '首次设置进度' });
    expect(stepper.querySelector('[aria-current="step"]')).toHaveTextContent('本机模型账号');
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

  it('names the step 本机模型账号, links to the account page and keeps the missing assistant warning (F04 / B02)', async () => {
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

    expect(await screen.findByRole('heading', { name: '本机模型账号' })).toBeInTheDocument();
    const stepper = screen.getByRole('navigation', { name: '首次设置进度' });
    expect(stepper.querySelector('[aria-current="step"]')).toHaveTextContent('本机模型账号');
    expect(screen.queryByRole('radiogroup')).toBeNull();
    expect(screen.queryByText(/AI 引擎|为 mobe 配置|我还没有这些引擎/)).toBeNull();
    expect(screen.getByText(/本机所有 Agent 共用/)).toBeVisible();
    expect(screen.queryByLabelText(/API 密钥|登录文件/)).toBeNull();

    await user.click(screen.getByRole('button', { name: '添加本机模型账号' }));
    expect(navigate).toHaveBeenCalledWith({ page: 'device', section: 'provider-keys' });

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

    await user.click(await screen.findByRole('button', { name: '添加本机模型账号' }));
    expect(navigate).not.toHaveBeenCalled();
    expectUnavailableToast('添加本机模型账号暂不可用。');
  });

  it('lets signed-in users step back from the account step to inspect device readiness (B01)', async () => {
    const user = userEvent.setup();
    mountSettings({
      authenticated: true,
      accountActions: {
        getAccountState: vi.fn(async () =>
          snapshotOf({ status: 'authenticated', owner: 'alice@example.invalid' }, { status: 'ready' }),
        ),
      },
    });

    await screen.findByRole('heading', { name: '本机模型账号' });
    await user.click(screen.getByRole('button', { name: '返回上一步' }));
    expect(screen.getByText('当前设备已就绪')).toBeInTheDocument();
    expect(screen.queryByText(/AI 引擎/)).toBeNull();

    await user.click(screen.getByRole('button', { name: '继续添加本机模型账号' }));
    expect(screen.getByRole('heading', { name: '本机模型账号' })).toBeInTheDocument();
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

  it('connects LoginRequiredPage welcome transition into real App settings sign-in and ready account step', async () => {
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

    expect(await screen.findByRole('heading', { name: '你好，我是 mobé' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '立即加入' }));
    expect(screen.getByRole('heading', { name: '登录 mobe 账号' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '去登录' }));

    await user.click(await screen.findByRole('button', { name: '登录 mobe' }));
    expect(await screen.findByRole('heading', { name: '本机模型账号' })).toBeInTheDocument();
  });
});
