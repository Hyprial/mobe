/**
 * Decision record (ppx-v2 daemon proxy tests, 2026-12-12; ppx-n6-gui wiring):
 * - Verifies shared DaemonProxyDialog entries (current Device page + pre-login page) and remote-device
 *   omission, SET AND TEST ONLY controls, Test disclosure, keyboard-accessible segmented modes,
 *   immediate credential clear/reject on paste, simple Custom completeness, and useNotifyUnavailable
 *   feedback on Save/Reset/Test with zero requests or storage persistence, plus N6 get/set/conflict/fencing.
 */
import { useState } from 'react';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { GuiCapabilitiesProvider, type GuiCapabilities } from '../../../src/app/capabilities';
import { LoginRequiredPage } from '../../../src/app/LoginRequiredPage';
import { deviceModule } from '../../../src/app/routes/device';
import { AppShell } from '../../../src/app/shell/Shell';
import { type MethodAccess } from '../../../src/client';
import { createGeneratedClient } from '../../../src/client/generated';
import { unavailableNotice } from '../../../src/components/notifications';
import { contractExamples } from '../../../src/dev/contract-mock';
import {
  DaemonProxyRequestError,
  DevicePageView,
  type DaemonProxyApi,
  type DaemonProxySettings,
  type DevicePageActions,
  type DevicePageViewModel,
} from '../../../src/features/settings';
import { createEmptyState } from '../../../src/state/appReducer';
import { renderWithNotifications } from '../../support/notify-harness';

const ex = (m: string, name: string) =>
  structuredClone(contractExamples(m).find((e) => e.name === name)!.result) as unknown as DaemonProxySettings;
const deferred = <T,>() => {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
};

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

    expect(toastTexts().join(' ')).not.toContain('proxy.invalid');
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

describe('daemon proxy N6 wired controller and dialog behavior', () => {
  const PROXY = 'http://proxy.example.test:8080';
  const DEFAULT_0 = () => ex('daemon.proxy.get', 'default-unconfigured');
  const AUTO_ENV_1 = () => ex('daemon.proxy.get', 'auto-environment');
  const CUSTOM_3 = () => ex('daemon.proxy.get', 'custom-configured');
  const SET_CUSTOM_1 = () => ex('daemon.proxy.set', 'set-custom');
  const RESET_AUTO_2 = () => ex('daemon.proxy.set', 'reset-auto');
  const reqErr = (code: string, action: 'get' | 'set', dispatch: 'dispatched' | 'unknown', rev: number | null = null) =>
    new DaemonProxyRequestError(code, action, dispatch, `daemon.proxy.${action}`, rev);
  const btn = (r: HTMLElement, n: string | RegExp) => within(r).getByRole('button', { name: n });
  const radio = (r: HTMLElement, n: string) => within(r).getByRole('radio', { name: n });
  const field = (r: HTMLElement, n: RegExp) => within(r).getByLabelText(n);
  const hint = (r: HTMLElement) => r.querySelector('.daemon-proxy-mode-hint')?.textContent ?? '';
  const expectReload = (r: HTMLElement) => waitFor(() => expect(btn(r, '重新读取')).toBeInTheDocument());
  const expectToast = (t: string) => waitFor(() => expect(toastTexts()).toContain(t));
  const prelogin = (daemonProxy?: DaemonProxyApi) =>
    renderWithNotifications(<LoginRequiredPage page="chat" confirmed onLogin={vi.fn()} onRefresh={vi.fn()} daemonProxy={daemonProxy} />);
  const device = (daemonProxy?: DaemonProxyApi) =>
    renderWithNotifications(<DevicePageView model={deviceModel('current')} actions={stubActions()} daemonProxy={daemonProxy} />);
  const openDlg = async (user: ReturnType<typeof userEvent.setup>, trigger: string | RegExp = '网络代理') => {
    await user.click(await screen.findByRole('button', { name: trigger }));
    return screen.findByRole('dialog', { name: '网络代理' });
  };
  const closeDlg = async (user: ReturnType<typeof userEvent.setup>, dlg: HTMLElement) => {
    await user.click(btn(dlg, '关闭对话框'));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  };
  const fillCustom = async (user: ReturnType<typeof userEvent.setup>, dlg: HTMLElement, url: string, noProxy?: string) => {
    await user.click(radio(dlg, '自定义'));
    await user.type(field(dlg, /代理地址/), url);
    if (noProxy) await user.type(field(dlg, /排除地址/), noProxy);
  };

  it('gets on open, shows single source hint, saves against revision, resets Auto [], keeps Test unavailable', async () => {
    const user = userEvent.setup();
    const get = vi.fn(async () => DEFAULT_0());
    const set = vi.fn().mockResolvedValueOnce(SET_CUSTOM_1()).mockResolvedValueOnce(RESET_AUTO_2());
    device({ get, set });
    expect(get).not.toHaveBeenCalled();

    const dlg = await openDlg(user, /网络代理/);
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1));
    expect(radio(dlg, '自动')).toHaveAttribute('aria-checked', 'true');
    expect(dlg.querySelectorAll('.daemon-proxy-mode-hint')).toHaveLength(1);
    expect(hint(dlg)).toMatch(/当前来源：直连/);

    await fillCustom(user, dlg, PROXY, '.example.test');
    await user.click(btn(dlg, '保存'));
    await expectToast('已保存代理设置。');
    expect(set).toHaveBeenNthCalledWith(1, { expectedRevision: 0, mode: 'custom', endpoint: PROXY, noProxy: ['.example.test'] });
    expect(toastTexts().join(' ')).not.toContain('proxy.example.test');

    await user.click(btn(dlg, '测试连接'));
    await expectToast(unavailableNotice('测试代理连接').text);

    await user.click(btn(dlg, '重置'));
    await waitFor(() => expect(radio(dlg, '自动')).toHaveAttribute('aria-checked', 'true'));
    expect(set).toHaveBeenNthCalledWith(2, { expectedRevision: 1, mode: 'auto', noProxy: [] });
    expect(field(dlg, /排除地址/)).toHaveValue('');
  });

  it('preserves draft on PROXY_REVISION_CONFLICT and reloads before next save without retry', async () => {
    const user = userEvent.setup();
    const get = vi.fn().mockResolvedValueOnce(DEFAULT_0()).mockResolvedValueOnce({ ...AUTO_ENV_1(), revision: 2 });
    const set = vi.fn().mockRejectedValueOnce(reqErr('PROXY_REVISION_CONFLICT', 'set', 'dispatched', 2)).mockResolvedValueOnce({ ...SET_CUSTOM_1(), revision: 3 });

    prelogin({ get, set });
    const dlg = await openDlg(user);
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1));
    await fillCustom(user, dlg, 'http://unsaved-draft.invalid:8080', 'keep.invalid');
    await user.click(btn(dlg, '保存'));
    await expectReload(dlg);
    expect(set).toHaveBeenCalledTimes(1);
    expect(field(dlg, /代理地址/)).toHaveValue('http://unsaved-draft.invalid:8080');
    expect(field(dlg, /排除地址/)).toHaveValue('keep.invalid');
    expect(btn(dlg, '保存')).toBeDisabled();
    expect(toastTexts().join(' ')).not.toContain('unsaved-draft.invalid');

    await user.click(btn(dlg, '重新读取'));
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    await fillCustom(user, dlg, PROXY);
    await user.click(btn(dlg, '保存'));
    await waitFor(() => expect(set).toHaveBeenCalledTimes(2));
    expect(set).toHaveBeenNthCalledWith(2, { expectedRevision: 2, mode: 'custom', endpoint: PROXY, noProxy: [] });
  });

  it('handles INVALID_ARGUMENT, SUBMIT_OUTCOME_UNKNOWN, read errors and read-only admission', async () => {
    const user = userEvent.setup();
    const get = vi.fn().mockRejectedValueOnce(reqErr('SERVICE_UNAVAILABLE', 'get', 'dispatched')).mockResolvedValue(DEFAULT_0());
    const set = vi.fn()
      .mockRejectedValueOnce(reqErr('INVALID_ARGUMENT', 'set', 'dispatched'))
      .mockRejectedValueOnce(reqErr('SUBMIT_OUTCOME_UNKNOWN', 'set', 'unknown'));

    const r1 = prelogin({ get, set });
    const dlg = await openDlg(user);
    await waitFor(() => expect(within(dlg).getByText('读取失败')).toBeInTheDocument());
    expect(btn(dlg, '保存')).toBeDisabled();
    await user.click(btn(dlg, '重新读取'));
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    await fillCustom(user, dlg, 'bad-scheme://leak-check.invalid:1080');
    await user.click(btn(dlg, '保存'));
    await waitFor(() => expect(set).toHaveBeenCalledTimes(1));
    expect(dlg.textContent).not.toContain('leak-check.invalid');
    expect(field(dlg, /代理地址/)).toHaveValue('bad-scheme://leak-check.invalid:1080');
    await user.click(btn(dlg, '保存'));
    await expectReload(dlg);
    expect(btn(dlg, '保存')).toBeDisabled();
    expect(set).toHaveBeenCalledTimes(2);
    r1.unmount();

    const roGet = vi.fn(async () => AUTO_ENV_1());
    device({ get: roGet, setRefusal: { code: 'WRITE_METHOD_UNVERIFIED', source: 'daemon.proxy.set' } });
    const roDlg = await openDlg(user, /网络代理/);
    await waitFor(() => expect(roGet).toHaveBeenCalledTimes(1));
    await user.click(btn(roDlg, '保存'));
    await expectToast(unavailableNotice('保存代理设置').text);
    await user.click(btn(roDlg, '重置'));
    await expectToast(unavailableNotice('重置代理设置').text);
  });

  it('fences late get and set replies after dismissal and connection rebind', async () => {
    const user = userEvent.setup();
    const firstSave = deferred<DaemonProxySettings>();
    const slowGet = deferred<DaemonProxySettings>();
    const slowSignals: AbortSignal[] = [];
    const apis: Record<'first' | 'old' | 'new', DaemonProxyApi> = {
      first: { get: vi.fn(async () => DEFAULT_0()), set: vi.fn(() => firstSave.promise) },
      old: { get: vi.fn((s?: AbortSignal) => { if (s) slowSignals.push(s); return slowGet.promise; }), set: vi.fn() },
      new: { get: vi.fn(async () => CUSTOM_3()), set: vi.fn() },
    };
    function RebindHost() {
      const [stage, setStage] = useState<'first' | 'old' | 'new'>('first');
      return <>
        <button type="button" onClick={() => setStage('old')}>old</button>
        <button type="button" onClick={() => setStage('new')}>new</button>
        <LoginRequiredPage page="chat" confirmed onLogin={vi.fn()} onRefresh={vi.fn()} daemonProxy={apis[stage]} />
      </>;
    }

    renderWithNotifications(<RebindHost />);
    const dlg = await openDlg(user);
    await waitFor(() => expect(apis.first.get).toHaveBeenCalledTimes(1));
    await user.click(radio(dlg, '关闭'));
    await user.click(btn(dlg, '保存'));
    await waitFor(() => expect(apis.first.set).toHaveBeenCalledTimes(1));
    await closeDlg(user, dlg);
    firstSave.resolve(RESET_AUTO_2());
    await Promise.resolve();
    expect(toastTexts()).toEqual([]);

    await user.click(screen.getByRole('button', { name: 'old' }));
    expect(apis.old.get).not.toHaveBeenCalled();
    const openD = await openDlg(user);
    await waitFor(() => expect(apis.old.get).toHaveBeenCalledTimes(1));
    await user.click(screen.getByRole('button', { name: 'new' }));
    expect(slowSignals[0]?.aborted).toBe(true);
    await waitFor(() => expect(radio(openD, '自定义')).toHaveAttribute('aria-checked', 'true'));
    slowGet.resolve(DEFAULT_0());
    await Promise.resolve();
    expect(field(openD, /代理地址/)).toHaveValue(PROXY);
  });

  it('wires AppShell pre-login and deviceModule.createPorts from admitted connection with all source hints', async () => {
    const user = userEvent.setup();
    const snapshots: readonly { readonly snapshot: DaemonProxySettings; readonly pattern: RegExp }[] = [
      { snapshot: AUTO_ENV_1(), pattern: /当前来源：启动环境变量代理/ },
      { snapshot: { ...AUTO_ENV_1(), source: 'system' }, pattern: /当前来源：系统代理设置/ },
      { snapshot: { ...AUTO_ENV_1(), source: 'unavailable' }, pattern: /当前来源：未生效.*不会回退直连/ },
      { snapshot: { ...AUTO_ENV_1(), mode: 'off', source: 'direct' }, pattern: /当前来源：直连（已关闭代理）/ },
    ];
    let idx = 0;
    const invoke = vi.fn().mockImplementation(async () => snapshots[idx % snapshots.length]!.snapshot);
    const client = createGeneratedClient({ invoke });
    const allowProxy: MethodAccess = (m) =>
      m === 'daemon.proxy.get' || m === 'daemon.proxy.set' ? { available: true } : { available: false, code: 'METHOD_NOT_FOUND' };
    const caps: GuiCapabilities = { account: {}, client, methodAccess: allowProxy };

    const r1 = renderWithNotifications(<GuiCapabilitiesProvider value={caps}><AppShell state={createEmptyState()} dispatch={vi.fn()} /></GuiCapabilitiesProvider>);
    expect(invoke).not.toHaveBeenCalled();
    const shellDlg = await openDlg(user);
    await waitFor(() => expect(invoke).toHaveBeenCalledWith('daemon.proxy.get', {}, expect.objectContaining({ retry: 'safe' })));
    expect(hint(shellDlg)).toMatch(/环境变量/);
    r1.unmount();

    invoke.mockClear();
    const r2 = renderWithNotifications(
      <GuiCapabilitiesProvider value={{ ...caps, methodAccess: () => ({ available: false, code: 'METHOD_NOT_FOUND' }) }}>
        <AppShell state={createEmptyState()} dispatch={vi.fn()} />
      </GuiCapabilitiesProvider>,
    );
    expect(within(await openDlg(user)).getByText('尚未读取')).toBeInTheDocument();
    expect(invoke).not.toHaveBeenCalled();
    r2.unmount();

    const ports = deviceModule.createPorts!({ client, methodAccess: allowProxy }) as { readonly daemonProxy?: DaemonProxyApi };
    device(ports.daemonProxy);
    for (const entry of snapshots) {
      const dlg = await openDlg(user, /网络代理/);
      await waitFor(() => expect(hint(dlg)).toMatch(entry.pattern));
      expect(dlg.querySelectorAll('.daemon-proxy-mode-hint')).toHaveLength(1);
      idx += 1;
      await closeDlg(user, dlg);
    }
  });

  it('rejects Contract Mock revision/mode/field mismatch, allows same-state no-op, blocks same-tick double submit, clears @ exclusions', async () => {
    const user = userEvent.setup();
    const revDropSet = vi.fn(async () => SET_CUSTOM_1());
    const r1 = prelogin({ get: vi.fn(async () => CUSTOM_3()), set: revDropSet });
    const d1 = await openDlg(user);
    await waitFor(() => expect(field(d1, /代理地址/)).toHaveValue(PROXY));
    await user.click(field(d1, /排除地址/));
    await user.paste('user:pass@corp.invalid');
    expect(field(d1, /排除地址/)).toHaveValue('');
    expect(within(d1).getByRole('alert')).toHaveTextContent('已清除包含凭据');
    await user.click(btn(d1, '保存'));
    expect(revDropSet).not.toHaveBeenCalled();
    await user.type(field(d1, /排除地址/), '.example.test');
    await user.click(btn(d1, '保存'));
    await expectReload(d1);
    expect(field(d1, /排除地址/)).toHaveValue('.example.test');
    expect(toastTexts()).toEqual([]);
    r1.unmount();

    for (const action of ['保存', '重置'] as const) {
      const rx = prelogin({ get: vi.fn(async () => AUTO_ENV_1()), set: vi.fn(async () => SET_CUSTOM_1()) });
      const dx = await openDlg(user);
      await waitFor(() => expect(radio(dx, '自动')).toHaveAttribute('aria-checked', 'true'));
      if (action === '保存') await fillCustom(user, dx, PROXY, '.example.test');
      await user.click(btn(dx, action));
      await expectReload(dx);
      if (action === '保存') expect(field(dx, /代理地址/)).toHaveValue(PROXY);
      expect(toastTexts()).toEqual([]);
      rx.unmount();
    }

    const pendingNoop = deferred<DaemonProxySettings>();
    const noopSet = vi.fn(() => pendingNoop.promise);
    prelogin({ get: vi.fn(async () => CUSTOM_3()), set: noopSet });
    const d4 = await openDlg(user);
    await waitFor(() => expect(field(d4, /代理地址/)).toHaveValue(PROXY));
    fireEvent.click(btn(d4, '保存'));
    fireEvent.click(btn(d4, '保存'));
    expect(noopSet).toHaveBeenCalledTimes(1);
    pendingNoop.resolve(CUSTOM_3());
    await expectToast('已保存代理设置。');
  });
});
