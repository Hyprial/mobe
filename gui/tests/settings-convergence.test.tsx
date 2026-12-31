/*
 * Decision record (GUI rework P4 layer D, 2026-12-09): the settings page is framed by the shell page, so the
 * test reads the frame's data-shell-page. The device page is reached from the sidebar's devices popover, not a
 * main tab; the devices trigger carries no aria-current. The sign-in block exists only for a signed-out account
 * whose composition can read or log in, so the account stub provides a signed-out read.
 */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { App } from '../src/App';
import { AppShell } from '../src/app/AppShell';
import { createBackendConnection } from '../src/app/backend';
import { contractExamples } from '../src/dev/contract-mock';
import { appReducer, createEmptyState } from '../src/state/appReducer';
import { GuiCapabilitiesProvider } from '../src/app/capabilities';
import { pageRoute } from '../src/state/routes';
import { stubAccountActions } from './support/account-actions';
import { signedInDeviceCapabilities } from './support/demo-baseline';

describe('settings user/org convergence', () => {
  it('keeps only account access on the settings page', async () => {
    const dispatch = vi.fn();
    const state = appReducer(createEmptyState(), { type: 'navigate', ...pageRoute('settings') });
    const { container } = render(<GuiCapabilitiesProvider value={{ account: stubAccountActions({
      getAccountState: async () => ({ account: { status: 'unauthenticated' as const }, device: { status: 'not-ready' as const } }),
    }) }}>
      <AppShell state={state} dispatch={dispatch} />
    </GuiCapabilitiesProvider>);

    expect(container.querySelector('.app-frame')?.getAttribute('data-shell-page')).toBe('settings');
    expect(screen.getByRole('heading', { name: '用户设置' })).toBeInTheDocument();
    expect(await screen.findByRole('region', { name: '账号登录' })).toHaveTextContent('未登录');
    expect(screen.queryByRole('button', { name: '打开设备' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '打开组织' })).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '应用设置' })).not.toBeInTheDocument();

    for (const name of [
      '当前设备',
      '用户与平台身份绑定',
      '查询身份绑定',
      '管理本地用户与绑定',
      '模型服务',
      '本机服务与维护',
      '服务更新状态',
      '主机列表',
      '在线诊断',
      '日志事件摘要',
      '本机服务管理',
      '本机诊断',
      '个人消息代理',
      '网络配置',
      '自动升级策略',
    ]) {
      expect(screen.queryByRole('heading', { name })).not.toBeInTheDocument();
    }
    expect(screen.queryByLabelText('DeepSeek API Key')).not.toBeInTheDocument();
  });

  it('changes the installation update track from the account menu and displays the reread track', async () => {
    window.Element.prototype.hasPointerCapture ??= () => false;
    window.Element.prototype.releasePointerCapture ??= () => {};
    window.Element.prototype.setPointerCapture ??= () => {};
    window.HTMLElement.prototype.scrollIntoView ??= () => {};
    const published = contractExamples('autoupdate.status').find((example) => example.name === 'idle');
    if (!published || !('result' in published)) throw new Error('missing update status example');
    const calls: Array<{ method: string; params: object }> = [];
    let track = 'nightly';
    const connection = createBackendConnection({
      async invoke<TResult>(method: string, params: object = {}): Promise<TResult> {
        calls.push({ method, params });
        if (method === 'onboarding.status') {
          return { operations: [], nextActions: [], ok: true, phase: 'serving', authenticated: true, owner: 'user:alice', deviceReady: true, initialized: true } as TResult;
        }
        if (method === 'autoupdate.configure') track = (params as { track: string }).track;
        if (method === 'daemon.status') return { running: true, version: '0.5.7', phase: 'serving' } as TResult;
        if (method === 'autoupdate.check') {
          return { currentVersion: '0.5.7', availableVersion: '0.5.8', track, availableDecision: 'upgrade' } as TResult;
        }
        return { ...(published.result as object), track } as TResult;
      },
    }, {
      interfaceVersion: 1, driver: 'contract-mock', phase: 'ready', generation: 'test', catalogDigest: 'test',
      methods: ['onboarding.status', 'daemon.status', 'autoupdate.status', 'autoupdate.configure', 'autoupdate.check'].map((name) => ({
        name, callable: true, state: 'available', mutates: name === 'autoupdate.configure',
      })),
      verifiedWrites: ['autoupdate.configure'],
    });
    const user = userEvent.setup();
    render(<App backend={{ status: 'connected', connection }} />);

    await user.click(await screen.findByRole('button', { name: '我的账号' }));
    await user.click(await screen.findByRole('button', { name: '用户设置' }));
    const appSettings = await screen.findByRole('region', { name: '应用设置' });
    expect(calls.some(({ method }) => method.startsWith('autoupdate.'))).toBe(false);
    await user.click(within(appSettings).getByRole('button', { name: '更新' }));
    expect(await screen.findByRole('heading', { level: 1, name: '更新' })).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '迁移记录' })).toBeNull();
    expect(await screen.findByText(/共用此安装的所有配置目录.*下次升级生效，不会自动降级/)).toBeInTheDocument();
    const select = await screen.findByRole('combobox', { name: '更新轨道' });
    expect(select).toHaveTextContent('nightly');
    expect(await screen.findByText(/当前版本.*0\.5\.7/)).toBeInTheDocument();
    expect(calls.some(({ method }) => method === 'autoupdate.check')).toBe(false);
    await user.click(await screen.findByRole('button', { name: '检查更新' }));
    expect(await screen.findByText(/有可用更新.*0\.5\.8/)).toBeInTheDocument();
    await user.click(select);
    await user.click(await screen.findByRole('option', { name: 'internal' }));
    await waitFor(() => expect(select).toHaveTextContent('internal'));
    expect(screen.queryByText(/有可用更新/)).toBeNull();
    expect(calls.filter(({ method }) => method.startsWith('autoupdate.'))).toEqual([
      { method: 'autoupdate.status', params: {} },
      { method: 'autoupdate.check', params: {} },
      { method: 'autoupdate.configure', params: { track: 'internal' } },
      { method: 'autoupdate.status', params: {} },
    ]);
  });

  it('reaches the device page from the devices popover, outside the settings list', async () => {
    const user = userEvent.setup();
    render(<App capabilities={signedInDeviceCapabilities()} />);

    await user.click(await screen.findByRole('button', { name: '设备' }));
    await user.click(await screen.findByRole('button', { name: '这台设备 的设置' }));

    await waitFor(() => expect(document.querySelector('.app-frame')?.getAttribute('data-shell-page')).toBe('device'));
    expect(screen.getByRole('heading', { level: 1, name: '这台设备' })).toBeInTheDocument();
  });
});
