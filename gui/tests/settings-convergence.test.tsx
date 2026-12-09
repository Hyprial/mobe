/*
 * Decision record (GUI rework P4 layer D, 2026-12-09): the settings page is framed by the shell page, so the
 * test reads the frame's data-shell-page. The device page is reached from the sidebar's devices popover, not a
 * main tab; the devices trigger carries no aria-current. The sign-in block exists only for a signed-out account
 * whose composition can read or log in, so the account stub provides a signed-out read.
 */
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { App } from '../src/App';
import { AppShell } from '../src/app/AppShell';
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

  it('reaches the device page from the devices popover, outside the settings list', async () => {
    const user = userEvent.setup();
    render(<App capabilities={signedInDeviceCapabilities()} />);

    await user.click(await screen.findByRole('button', { name: '设备' }));
    await user.click(await screen.findByRole('button', { name: '这台设备 的设置' }));

    await waitFor(() => expect(document.querySelector('.app-frame')?.getAttribute('data-shell-page')).toBe('device'));
    expect(screen.getByRole('heading', { level: 1, name: '这台设备' })).toBeInTheDocument();
  });
});
