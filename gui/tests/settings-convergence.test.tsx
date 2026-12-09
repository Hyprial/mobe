import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { App } from '../src/App';
import { AppShell } from '../src/app/AppShell';
import { appReducer, createEmptyState } from '../src/state/appReducer';
import { GuiCapabilitiesProvider } from '../src/app/capabilities';
import { pageRoute } from '../src/state/routes';
import { stubAccountActions } from './support/account-actions';
import { signedInDeviceCapabilities } from './support/demo-baseline';

describe('settings user/org convergence', () => {
  it('keeps only account access on the settings page', () => {
    const dispatch = vi.fn();
    const state = appReducer(createEmptyState(), { type: 'navigate', ...pageRoute('settings') });
    const { container } = render(<GuiCapabilitiesProvider value={{ account: stubAccountActions() }}>
      <AppShell state={state} dispatch={dispatch} />
    </GuiCapabilitiesProvider>);

    expect(container.querySelector('[data-page="settings"]')).not.toBeNull();
    expect(screen.getByRole('heading', { name: '用户设置' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: '账号登录' })).toBeInTheDocument();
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

  it('exposes device as an external main tab', async () => {
    const user = userEvent.setup();
    render(<App capabilities={signedInDeviceCapabilities()} />);

    await user.click(screen.getByRole('button', { name: '设备' }));

    expect(screen.getByRole('button', { name: '设备' })).toHaveAttribute('aria-current', 'page');
    expect(document.querySelector('[data-page="device"]')).not.toBeNull();
    expect(screen.getByRole('heading', { level: 1, name: '设备' })).toBeInTheDocument();
  });
});
