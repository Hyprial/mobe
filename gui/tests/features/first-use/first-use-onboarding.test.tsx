/**
 * Behavior tests for DEV-UI-06 #522 F01-F04 and B01-B03 first-use onboarding
 * through the real SettingsPageRoute (deviceModule) and first-use components.
 */
import { resolve } from 'node:path';
import { readFileSync } from 'node:fs';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { createUnwiredGateway, UNWIRED_SNAPSHOT, type OrgDomainSnapshot } from '../../../src/features/org';
import { App } from '../../../src/App';
import { PiGuideDialog } from '../../../src/app/first-use';
import { deviceModule } from '../../../src/app/routes/device';
import type { RouteContext } from '../../../src/app/routes/types';
import { ThemeProvider } from '../../../src/app/theme';
import { AccountSessionProvider, type AccountActions, type AccountSnapshot } from '../../../src/features/account';
import type { DeviceApis } from '../../../src/features/settings';
import type { GuiRoute } from '../../../src/state/routes';
import { expectUnavailableToast, renderWithNotifications } from '../../support/notify-harness';

type SettingsRoute = Extract<GuiRoute, { page: 'settings' }>;

interface MountOptions {
  readonly accountActions: AccountActions;
  readonly authenticated: boolean;
  readonly hasDeviceRead?: boolean;
  readonly hasProviders?: boolean;
  readonly route?: SettingsRoute;
}

function mountSettings({
  accountActions,
  authenticated,
  hasDeviceRead = true,
  hasProviders = true,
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
  const providers = hasProviders ? ({ list: vi.fn() } as unknown) : undefined;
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
    ports: { device, providers, platforms: {}, profile: {}, avatar: {} },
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
    const links = [...metadata.head.querySelectorAll<HTMLLinkElement>('link[rel="help"]')];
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

  function mountOrgSettings(
    snapshot: Pick<OrgDomainSnapshot, 'status' | 'orgs'>,
    refused = false,
    device: AccountSnapshot['device'] = { status: 'ready' },
  ) {
    const joinByLink = vi.fn();
    renderWithNotifications(<App capabilities={{
      account: {
        getAccountState: vi.fn(async () =>
          snapshotOf({ status: 'authenticated', owner: 'alice@example.invalid' }, device)),
      },
      orgSource: {
        initial: { ...UNWIRED_SNAPSHOT, ...snapshot },
        createGateway: () => ({ ...createUnwiredGateway(), joinByLink }),
        refusal: (method) => refused && method === 'joinByLink' ? { code: 'METHOD_NOT_FOUND' } : null,
      },
    }} initialPage="settings" />);
    return joinByLink;
  }

  it('keeps personal setup for existing members', async () => {
    mountOrgSettings({ status: 'ready', orgs: [{
      id: 'group-acme', name: 'acme', kind: 'work', role: 'member', lifecycle: 'active',
      ownerLabel: null, authorityDevice: null, deviceCount: null, parentId: null, tailnetId: null,
    }] });
    expect(await screen.findByRole('heading', { name: '为 mobe 配置 AI 引擎' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '继续加入组织' })).toBeNull();
  });

  it.each(['error', 'loading', 'ready'] as const)('keeps personal setup if the list is %s and joining is not confirmed', async (status) => {
    mountOrgSettings({ status, orgs: [] }, status === 'ready');
    expect(await screen.findByRole('heading', { name: '为 mobe 配置 AI 引擎' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '继续加入组织' })).toBeNull();
  });

  it('keeps the join step pending until device readiness is confirmed', async () => {
    mountOrgSettings({ status: 'ready', orgs: [] }, false, { status: 'not-ready' });
    const progress = await screen.findByRole('navigation', { name: '首次设置进度' });
    expect(within(progress).getByText('加入组织').closest('li')).toHaveAttribute('data-status', 'pending');
    expect(screen.queryByRole('button', { name: '继续加入组织' })).toBeNull();
  });

  it('opens an invitation without configuring an engine or submitting a link', async () => {
    const user = userEvent.setup();
    const joinByLink = mountOrgSettings({ status: 'ready', orgs: [] });
    await user.click(await screen.findByRole('button', { name: '继续加入组织' }));
    expect(await screen.findByLabelText('邀请码或邀请链接')).toBeInTheDocument();
    expect(screen.queryByText('接入引擎')).toBeNull();
    expect(joinByLink).not.toHaveBeenCalled();
    await user.keyboard('{Escape}');
    await user.click(screen.getByRole('button', { name: '配置个人 AI' }));
    expect(screen.getByRole('heading', { name: '为 mobe 配置 AI 引擎' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '返回上一步' }));
    expect(screen.getByRole('button', { name: '继续加入组织' })).toBeEnabled();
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
