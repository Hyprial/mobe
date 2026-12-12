/**
 * Decision record (ppx-v2 daemon proxy tests, 2026-12-12):
 * - Verifies shared DaemonProxyDialog entries (current Device page + pre-login page) and remote-device
 *   omission, SET AND TEST ONLY controls, Test disclosure, keyboard-accessible segmented modes,
 *   immediate credential clear/reject on paste, simple Custom completeness, and useNotifyUnavailable
 *   feedback on Save/Reset/Test with zero requests or storage persistence.
 */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LoginRequiredPage } from '../../../src/app/LoginRequiredPage';
import { unavailableNotice } from '../../../src/components/notifications';
import {
  DevicePageView,
  type DevicePageActions,
  type DevicePageViewModel,
} from '../../../src/features/settings';
import { renderWithNotifications } from '../../support/notify-harness';

function deviceModel(scope: 'current' | 'remote'): DevicePageViewModel {
  return {
    status: 'ready',
    scope,
    title: scope === 'current' ? '本机' : '远程设备',
    presence: scope === 'current' ? 'online' : 'offline',
    presenceText: scope === 'current' ? null : '离线',
    offlineBanner: null,
    daemon: scope === 'current' ? { kind: 'ready', label: '运行中' } : null,
    facts: [],
    agents: scope === 'current' ? { kind: 'list', rows: [] } : { kind: 'count', count: 1 },
    sections: [{ id: 'diagnostics', label: '运行诊断', manageHere: scope === 'current' }],
    restart: null,
  };
}

function stubActions(): DevicePageActions {
  return {
    onRefresh: vi.fn(),
    onRetryDevices: vi.fn(),
    onBackToDevices: vi.fn(),
    onOpenSection: vi.fn(),
    onOpenAgent: vi.fn(),
    onCancelRestart: vi.fn(),
  };
}

function toastTexts(): string[] {
  return [...document.querySelectorAll('.toast-host .toast-text')].map((node) => node.textContent ?? '');
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('daemon proxy shared dialog', () => {
  it('opens from the current Device page with focus return and is omitted on remote devices', async () => {
    const user = userEvent.setup();
    const { unmount } = renderWithNotifications(
      <DevicePageView model={deviceModel('current')} actions={stubActions()} />,
    );

    const trigger = screen.getByRole('button', { name: /网络代理/ });
    await user.click(trigger);
    expect(await screen.findByRole('dialog', { name: '网络代理' })).toBeInTheDocument();

    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(trigger).toHaveFocus();

    unmount();
    renderWithNotifications(<DevicePageView model={deviceModel('remote')} actions={stubActions()} />);
    expect(screen.queryByRole('button', { name: /网络代理/ })).toBeNull();
  });

  it('opens from the pre-login page without triggering login, refresh or network calls', async () => {
    const user = userEvent.setup();
    const onLogin = vi.fn();
    const onRefresh = vi.fn();
    const fetchSpy = vi.spyOn(globalThis, 'fetch');

    const { rerender } = renderWithNotifications(
      <LoginRequiredPage page="chat" confirmed onLogin={onLogin} onRefresh={onRefresh} />,
    );
    await user.click(screen.getByRole('button', { name: '网络代理' }));
    expect(await screen.findByRole('dialog', { name: '网络代理' })).toBeInTheDocument();
    expect(onLogin).not.toHaveBeenCalled();
    expect(onRefresh).not.toHaveBeenCalled();
    expect(fetchSpy).not.toHaveBeenCalled();

    rerender(<LoginRequiredPage page="chat" confirmed={false} onLogin={onLogin} onRefresh={onRefresh} />);
    expect(screen.getByRole('button', { name: '网络代理' })).toBeInTheDocument();
  });

  it('renders SET AND TEST ONLY controls, unread state, Test disclosure and keyboard segmented modes', async () => {
    const user = userEvent.setup();
    const storageGet = vi.spyOn(Storage.prototype, 'getItem');
    const storageSet = vi.spyOn(Storage.prototype, 'setItem');

    renderWithNotifications(<DevicePageView model={deviceModel('current')} actions={stubActions()} />);
    await user.click(screen.getByRole('button', { name: /网络代理/ }));
    const dialog = await screen.findByRole('dialog', { name: '网络代理' });

    expect(within(dialog).getByText('尚未读取')).toBeInTheDocument();
    expect(within(dialog).getByText(/固定公开目标.*对比直连与代理路径.*不自动重试/)).toBeInTheDocument();
    expect(dialog.querySelector('input[type="password"]')).toBeNull();
    expect(dialog.textContent).not.toMatch(/重启|覆盖范围|生效模块|消费方|SOCKS/);

    const autoRadio = within(dialog).getByRole('radio', { name: '自动' });
    const offRadio = within(dialog).getByRole('radio', { name: '关闭' });
    const customRadio = within(dialog).getByRole('radio', { name: '自定义' });
    expect(autoRadio).toHaveAttribute('aria-checked', 'false');
    expect(within(dialog).queryByLabelText(/代理地址/)).toBeNull();

    await user.click(autoRadio);
    expect(autoRadio).toHaveAttribute('aria-checked', 'true');
    await user.keyboard('{ArrowRight}');
    expect(offRadio).toHaveAttribute('aria-checked', 'true');
    expect(offRadio).toHaveFocus();
    await user.keyboard('{End}');
    expect(customRadio).toHaveAttribute('aria-checked', 'true');
    expect(within(dialog).getByLabelText(/代理地址/)).toBeInTheDocument();
    await user.keyboard('{Home}');
    expect(autoRadio).toHaveAttribute('aria-checked', 'true');
    expect(within(dialog).queryByLabelText(/代理地址/)).toBeNull();

    expect(storageGet).not.toHaveBeenCalled();
    expect(storageSet).not.toHaveBeenCalled();
  });

  it('clears credential-bearing paste immediately and checks Custom completeness', async () => {
    const user = userEvent.setup();
    renderWithNotifications(
      <LoginRequiredPage page="chat" confirmed onLogin={vi.fn()} onRefresh={vi.fn()} />,
    );
    await user.click(screen.getByRole('button', { name: '网络代理' }));
    const dialog = await screen.findByRole('dialog', { name: '网络代理' });

    await user.click(within(dialog).getByRole('radio', { name: '自定义' }));
    const addressInput = within(dialog).getByLabelText(/代理地址/);

    await user.click(addressInput);
    await user.paste('http://user:pass@proxy.invalid:8080');
    expect(addressInput).toHaveValue('');
    expect(within(dialog).getByRole('alert')).toHaveTextContent('已清除包含凭据的地址');
    expect(toastTexts()).toEqual([]);

    await user.click(within(dialog).getByRole('button', { name: '保存' }));
    expect(within(dialog).getByRole('alert')).toHaveTextContent('请填写代理地址');
    expect(toastTexts()).toEqual([]);
  });

  it('reports Save, Reset and Test via useNotifyUnavailable without requests or draft persistence', async () => {
    const user = userEvent.setup();
    const fetchSpy = vi.spyOn(globalThis, 'fetch');
    const storageSet = vi.spyOn(Storage.prototype, 'setItem');

    renderWithNotifications(
      <LoginRequiredPage page="chat" confirmed onLogin={vi.fn()} onRefresh={vi.fn()} />,
    );
    await user.click(screen.getByRole('button', { name: '网络代理' }));
    const dialog = await screen.findByRole('dialog', { name: '网络代理' });

    await user.click(within(dialog).getByRole('radio', { name: '自定义' }));
    await user.type(within(dialog).getByLabelText(/代理地址/), 'http://proxy.invalid:8080');
    await user.type(within(dialog).getByLabelText(/排除地址/), 'host.invalid, .corp.invalid');

    await user.click(within(dialog).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(toastTexts()).toContain(unavailableNotice('保存代理设置').text));

    await user.click(within(dialog).getByRole('button', { name: '测试连接' }));
    await waitFor(() => expect(toastTexts()).toContain(unavailableNotice('测试代理连接').text));

    await user.click(within(dialog).getByRole('button', { name: '重置' }));
    await waitFor(() => expect(toastTexts()).toContain(unavailableNotice('重置代理设置').text));

    expect(within(dialog).getByText('尚未读取')).toBeInTheDocument();
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(storageSet).not.toHaveBeenCalled();

    await user.click(within(dialog).getByRole('button', { name: '关闭对话框' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

    await user.click(screen.getByRole('button', { name: '网络代理' }));
    const reopened = await screen.findByRole('dialog', { name: '网络代理' });
    expect(within(reopened).getByRole('radio', { name: '自定义' })).toHaveAttribute('aria-checked', 'false');
    expect(within(reopened).getByLabelText(/排除地址/)).toHaveValue('');
  });
});
