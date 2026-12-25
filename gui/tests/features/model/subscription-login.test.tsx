/**
 * Decision record (GUI rework P4 layer A, 2026-12-09): the subscription login polls every two seconds on a
 * timeout chain, stops after three failed polls with a recheck button, cannot be closed by the backdrop or by
 * Esc while running (Esc cancels), and sends one cancel without waiting when the page goes away mid-flow.
 */
import { act, cleanup, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ProviderKeysView,
  ProviderRequestError,
  useProviderKeysController,
  type LoginFlow,
  type ProviderAccountsApi,
} from '../../../src/features/model';
import { expectUnavailableToast, renderWithNotifications } from '../../support/notify-harness';

function Page({ api }: { readonly api: ProviderAccountsApi }) {
  const { model, actions } = useProviderKeysController(api);
  return <ProviderKeysView model={model} actions={actions} />;
}

const waiting: LoginFlow = { operationId: 'op-1', state: 'waiting', userCode: 'AB-CD', verificationUrl: 'https://example.test/device' };
const flow = (state: LoginFlow['state']): LoginFlow => ({ ...waiting, state });

function fakeApi(overrides: Partial<ProviderAccountsApi> = {}) {
  return {
    list: vi.fn(async () => []),
    beginLogin: vi.fn(async () => waiting),
    loginStatus: vi.fn(async () => waiting),
    submitCallback: vi.fn(async () => flow('done')),
    cancelLogin: vi.fn(async () => undefined),
    ...overrides,
  } satisfies ProviderAccountsApi;
}

async function flush() {
  await act(async () => { await Promise.resolve(); await Promise.resolve(); });
}

async function advance(ms: number) {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
}

async function startLogin(api: ProviderAccountsApi, provider = 'example') {
  renderWithNotifications(<Page api={api} />);
  await flush();
  fireEvent.click(screen.getByRole('button', { name: '添加' }));
  const add = screen.getByRole('dialog', { name: '添加 provider' });
  fireEvent.click(within(add).getByRole('tab', { name: '账号登录' }));
  fireEvent.change(within(add).getByLabelText('Provider 名'), { target: { value: provider } });
  fireEvent.click(within(add).getByRole('button', { name: '开始登录' }));
  await flush();
  return screen.getByRole('dialog', { name: `登录 ${provider}` });
}

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { cleanup(); vi.useRealTimers(); });

describe('subscription login', () => {
  it('shows the code and the verification link, then polls every two seconds until done', async () => {
    const api = fakeApi({ loginStatus: vi.fn().mockResolvedValueOnce(waiting).mockResolvedValue(flow('done')) });
    const dialog = await startLogin(api);
    expect(api.beginLogin).toHaveBeenCalledWith('example');
    expect(within(dialog).getByTestId('login-user-code')).toHaveTextContent('AB-CD');
    const link = within(dialog).getByRole('link', { name: '打开登录网址' });
    expect(link).toHaveAttribute('href', 'https://example.test/device');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link.getAttribute('rel')).toContain('noopener');
    expect(within(dialog).getByText('等待你在浏览器里完成授权…')).toBeInTheDocument();
    await advance(1999);
    expect(api.loginStatus).not.toHaveBeenCalled();
    await advance(1);
    expect(api.loginStatus).toHaveBeenCalledTimes(1);
    await advance(2000);
    expect(api.loginStatus).toHaveBeenCalledTimes(2);
    expect(within(dialog).getByText('已登录 example。新账号已加入列表。')).toBeInTheDocument();
    await advance(6000);
    expect(api.loginStatus).toHaveBeenCalledTimes(2);
  });

  it('does not render a link for a verification address that is not https', async () => {
    for (const bad of ['javascript:alert(1)', 'http://example.test/device', 'https://user:pass@example.test/device']) {
      const dialog = await startLogin(fakeApi({ beginLogin: vi.fn(async () => ({ ...waiting, verificationUrl: bad })) }));
      expect(within(dialog).queryByRole('link', { name: '打开登录网址' })).toBeNull();
      cleanup();
    }
  });

  it('shows an actionable link for a URL-only waiting flow without a user code', async () => {
    const urlOnly: LoginFlow = { operationId: 'op-url', state: 'waiting', userCode: null, verificationUrl: 'https://example.test/auth' };
    const api = fakeApi({
      beginLogin: vi.fn(async () => urlOnly),
      loginStatus: vi.fn(async () => urlOnly),
    });
    const dialog = await startLogin(api);
    expect(within(dialog).queryByTestId('login-user-code')).toBeNull();
    expect(within(dialog).queryByRole('button', { name: '复制验证码' })).toBeNull();
    const link = within(dialog).getByRole('link', { name: '打开登录网址' });
    expect(link).toHaveAttribute('href', 'https://example.test/auth');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link.getAttribute('rel')).toContain('noopener');
    expect(link.getAttribute('rel')).toContain('noreferrer');
  });

  it('supports code-only and pending waiting flows independently', async () => {
    const codeOnly: LoginFlow = { operationId: 'op-code', state: 'waiting', userCode: 'XY-12', verificationUrl: null };
    const codeDialog = await startLogin(fakeApi({ beginLogin: vi.fn(async () => codeOnly), loginStatus: vi.fn(async () => codeOnly) }));
    expect(within(codeDialog).getByTestId('login-user-code')).toHaveTextContent('XY-12');
    expect(within(codeDialog).getByRole('button', { name: '复制验证码' })).toBeInTheDocument();
    expect(within(codeDialog).queryByRole('link', { name: '打开登录网址' })).toBeNull();
    cleanup();
    const pending: LoginFlow = { operationId: 'op-pending', state: 'waiting', userCode: null, verificationUrl: null };
    const pendingDialog = await startLogin(fakeApi({ beginLogin: vi.fn(async () => pending), loginStatus: vi.fn(async () => pending) }));
    expect(within(pendingDialog).queryByTestId('login-user-code')).toBeNull();
    expect(within(pendingDialog).queryByRole('button', { name: '复制验证码' })).toBeNull();
    expect(within(pendingDialog).queryByRole('link', { name: '打开登录网址' })).toBeNull();
    expect(within(pendingDialog).getByText('等待你在浏览器里完成授权…')).toBeInTheDocument();
  });

  it('keeps URL-only and pending waiting flows in waiting on stalled recheck without falling back to installing', async () => {
    const urlOnly: LoginFlow = { operationId: 'op-url', state: 'waiting', userCode: null, verificationUrl: 'https://example.test/auth' };
    let resolveRecheck!: (flow: LoginFlow) => void;
    const api = fakeApi({
      beginLogin: vi.fn(async () => urlOnly),
      loginStatus: vi.fn()
        .mockRejectedValueOnce(new ProviderRequestError('NETWORK_ERROR', 'poll', 'unknown'))
        .mockRejectedValueOnce(new ProviderRequestError('NETWORK_ERROR', 'poll', 'unknown'))
        .mockRejectedValueOnce(new ProviderRequestError('NETWORK_ERROR', 'poll', 'unknown'))
        .mockImplementationOnce(() => new Promise<LoginFlow>((resolve) => { resolveRecheck = resolve; }))
        .mockResolvedValue(urlOnly),
    });
    const dialog = await startLogin(api);
    await advance(6000);
    expect(within(dialog).getByText('状态暂时读不到')).toBeInTheDocument();
    expect(within(dialog).getByRole('link', { name: '打开登录网址' })).toHaveAttribute('href', 'https://example.test/auth');
    fireEvent.click(within(dialog).getByRole('button', { name: '重新检查' }));
    expect(within(dialog).getByText('等待你在浏览器里完成授权…')).toBeInTheDocument();
    expect(within(dialog).queryByText('正在准备登录组件…')).toBeNull();
    expect(within(dialog).getByRole('link', { name: '打开登录网址' })).toHaveAttribute('href', 'https://example.test/auth');
    await act(async () => { resolveRecheck({ ...urlOnly, state: 'done', verificationUrl: null }); });
    expect(within(dialog).getByText('已登录 example。新账号已加入列表。')).toBeInTheDocument();
    expect(within(dialog).queryByRole('link', { name: '打开登录网址' })).toBeNull();
    cleanup();
    const pending: LoginFlow = { operationId: 'op-pending', state: 'waiting', userCode: null, verificationUrl: null };
    const pendingApi = fakeApi({
      beginLogin: vi.fn(async () => pending),
      loginStatus: vi.fn()
        .mockRejectedValueOnce(new ProviderRequestError('NETWORK_ERROR', 'poll', 'unknown'))
        .mockRejectedValueOnce(new ProviderRequestError('NETWORK_ERROR', 'poll', 'unknown'))
        .mockRejectedValueOnce(new ProviderRequestError('NETWORK_ERROR', 'poll', 'unknown'))
        .mockImplementationOnce(() => new Promise<LoginFlow>(() => undefined)),
    });
    const pendingDialog = await startLogin(pendingApi);
    await advance(6000);
    expect(within(pendingDialog).getByText('状态暂时读不到')).toBeInTheDocument();
    fireEvent.click(within(pendingDialog).getByRole('button', { name: '重新检查' }));
    expect(within(pendingDialog).getByText('等待你在浏览器里完成授权…')).toBeInTheDocument();
    expect(within(pendingDialog).queryByText('正在准备登录组件…')).toBeNull();
    cleanup();
    const installing: LoginFlow = { operationId: 'op-inst', state: 'installing', userCode: null, verificationUrl: null };
    const installingApi = fakeApi({
      beginLogin: vi.fn(async () => installing),
      loginStatus: vi.fn()
        .mockRejectedValueOnce(new ProviderRequestError('NETWORK_ERROR', 'poll', 'unknown'))
        .mockRejectedValueOnce(new ProviderRequestError('NETWORK_ERROR', 'poll', 'unknown'))
        .mockRejectedValueOnce(new ProviderRequestError('NETWORK_ERROR', 'poll', 'unknown'))
        .mockImplementationOnce(() => new Promise<LoginFlow>(() => undefined)),
    });
    const installingDialog = await startLogin(installingApi);
    await advance(6000);
    expect(within(installingDialog).getByText('状态暂时读不到')).toBeInTheDocument();
    fireEvent.click(within(installingDialog).getByRole('button', { name: '重新检查' }));
    expect(within(installingDialog).getByText('正在准备登录组件…')).toBeInTheDocument();
  });

  it('clears obsolete codes and links when a later poll drops or replaces them', async () => {
    const nextFlow: LoginFlow = { operationId: 'op-1', state: 'waiting', userCode: null, verificationUrl: 'https://example.test/next' };
    const api = fakeApi({
      beginLogin: vi.fn(async () => waiting),
      loginStatus: vi.fn().mockResolvedValueOnce(nextFlow).mockResolvedValue({ operationId: 'op-1', state: 'done', userCode: null, verificationUrl: null }),
    });
    const dialog = await startLogin(api);
    expect(within(dialog).getByTestId('login-user-code')).toHaveTextContent('AB-CD');
    await advance(2000);
    expect(within(dialog).queryByTestId('login-user-code')).toBeNull();
    expect(within(dialog).queryByRole('button', { name: '复制验证码' })).toBeNull();
    expect(within(dialog).getByRole('link', { name: '打开登录网址' })).toHaveAttribute('href', 'https://example.test/next');
    await advance(2000);
    expect(within(dialog).queryByRole('link', { name: '打开登录网址' })).toBeNull();
    expect(within(dialog).getByText('已登录 example。新账号已加入列表。')).toBeInTheDocument();
  });

  it('treats a poll reply carrying a mismatched operation id as stalled and recovers on recheck', async () => {
    const api = fakeApi({
      beginLogin: vi.fn(async () => waiting),
      loginStatus: vi.fn()
        .mockResolvedValueOnce({ operationId: 'op-other', state: 'done', userCode: null, verificationUrl: null })
        .mockResolvedValueOnce(flow('done')),
    });
    const dialog = await startLogin(api);
    await advance(2000);
    expect(within(dialog).getByText('状态暂时读不到')).toBeInTheDocument();
    expect(within(dialog).queryByText(/已登录 example/)).toBeNull();
    expect(api.list).toHaveBeenCalledTimes(1);
    fireEvent.click(within(dialog).getByRole('button', { name: '重新检查' }));
    await flush();
    expect(api.loginStatus).toHaveBeenCalledTimes(2);
    expect(within(dialog).getByText('已登录 example。新账号已加入列表。')).toBeInTheDocument();
    expect(api.list).toHaveBeenCalledTimes(2);
  });

  it('treats a callback reply carrying a mismatched operation id as an unknown write without retry', async () => {
    const api = fakeApi({
      submitCallback: vi.fn(async () => ({ operationId: 'op-other', state: 'done' as const, userCode: null, verificationUrl: null })),
    });
    const dialog = await startLogin(api);
    fireEvent.click(within(dialog).getByText('浏览器跳到 localhost 打不开？'));
    fireEvent.change(within(dialog).getByLabelText('回调地址'), { target: { value: 'http://localhost:1455/auth/callback?code=x' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交回调地址' }));
    await flush();
    expect(screen.queryByRole('dialog', { name: '登录 example' })).toBeNull();
    expect(screen.getByText('这次操作没有成功，或没能确认。请先刷新列表核对；还不对，就在 Magpie 里修改，或更新 Magpie 后再试。')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    expect(api.submitCallback).toHaveBeenCalledTimes(1);
    await advance(10000);
    expect(api.loginStatus).not.toHaveBeenCalled();
    expect(api.cancelLogin).not.toHaveBeenCalled();
  });

  it('refreshes the directory after cancel and does not claim final outcome from cancel acknowledgment alone', async () => {
    const api = fakeApi();
    const dialog = await startLogin(api);
    expect(api.list).toHaveBeenCalledTimes(1);
    fireEvent.click(within(dialog).getByRole('button', { name: '取消登录' }));
    await flush();
    expect(api.cancelLogin).toHaveBeenCalledTimes(1);
    expect(api.list).toHaveBeenCalledTimes(2);
    expect(within(dialog).queryByTestId('login-user-code')).toBeNull();
    expect(within(dialog).queryByRole('link', { name: '打开登录网址' })).toBeNull();
    expect(within(dialog).getByText('已停止等待，请刷新列表核对登录状态。')).toBeInTheDocument();
    await advance(6000);
    expect(api.loginStatus).not.toHaveBeenCalled();
  });

  it('stops after three failed polls and checks again on request', async () => {
    const api = fakeApi({
      loginStatus: vi.fn()
        .mockRejectedValueOnce(new ProviderRequestError('NETWORK_ERROR', 'poll', 'unknown'))
        .mockRejectedValueOnce(new ProviderRequestError('NETWORK_ERROR', 'poll', 'unknown'))
        .mockRejectedValueOnce(new ProviderRequestError('NETWORK_ERROR', 'poll', 'unknown'))
        .mockResolvedValue(waiting),
    });
    const dialog = await startLogin(api);
    await advance(6000);
    expect(api.loginStatus).toHaveBeenCalledTimes(3);
    expect(within(dialog).getByText('状态暂时读不到')).toBeInTheDocument();
    await advance(10000);
    expect(api.loginStatus).toHaveBeenCalledTimes(3);
    fireEvent.click(within(dialog).getByRole('button', { name: '重新检查' }));
    await flush();
    expect(api.loginStatus).toHaveBeenCalledTimes(4);
    expect(within(dialog).getByText('等待你在浏览器里完成授权…')).toBeInTheDocument();
  });

  it('reports failure and cancellation in their own words', async () => {
    const failed = await startLogin(fakeApi({ loginStatus: vi.fn(async () => flow('failed')) }));
    await advance(2000);
    expect(within(failed).getByText(/登录没有完成/)).toBeInTheDocument();
    cleanup();
    const canceled = await startLogin(fakeApi({ loginStatus: vi.fn(async () => flow('canceled')) }));
    await advance(2000);
    expect(within(canceled).getByText('已取消登录，没有添加账号。')).toBeInTheDocument();
  });

  it('offers to start again or close after a cancellation', async () => {
    const api = fakeApi({ loginStatus: vi.fn(async () => flow('canceled')) });
    const dialog = await startLogin(api);
    await advance(2000);
    expect(within(dialog).queryByRole('button', { name: '完成' })).toBeNull();
    expect(within(dialog).getByRole('button', { name: '关闭' })).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: '重新开始' }));
    await flush();
    expect(api.beginLogin).toHaveBeenCalledTimes(2);
  });

  it('offers no callback form before the login has an operation', async () => {
    const dialog = await startLogin(fakeApi({ beginLogin: vi.fn(() => new Promise<LoginFlow>(() => undefined)) }));
    expect(within(dialog).getByText('正在开始登录…')).toBeInTheDocument();
    expect(within(dialog).queryByText('浏览器跳到 localhost 打不开？')).toBeNull();
  });

  it('fails at once with its own sentence when the gateway has account discovery off', async () => {
    const api = fakeApi({ loginStatus: vi.fn(async () => { throw new ProviderRequestError('MODEL_AUTH_UNAVAILABLE', 'poll', 'dispatched'); }) });
    const dialog = await startLogin(api);
    await advance(2000);
    expect(within(dialog).getByText('请在模型网关里开启订阅账号发现后再登录。')).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: '重新开始' })).toBeInTheDocument();
    await advance(10000);
    expect(api.loginStatus).toHaveBeenCalledTimes(1);
  });

  it('stops polling and says so when the status call is refused at runtime', async () => {
    const refused = Object.assign(new ProviderRequestError('METHOD_NOT_FOUND', 'poll', 'not-dispatched'), { method: 'user.provider.login.status' });
    const api = fakeApi({ loginStatus: vi.fn(async () => { throw refused; }) });
    const dialog = await startLogin(api);
    await advance(2000);
    expectUnavailableToast('账号登录暂不可用。');
    expect(within(dialog).getByText('状态暂时读不到')).toBeInTheDocument();
    await advance(10000);
    expect(api.loginStatus).toHaveBeenCalledTimes(1);
  });

  it('latches the page after a callback whose outcome is unknown and stops polling', async () => {
    const api = fakeApi({ submitCallback: vi.fn(async () => { throw new ProviderRequestError('NETWORK_ERROR', 'callback', 'unknown'); }) });
    const dialog = await startLogin(api);
    fireEvent.click(within(dialog).getByText('浏览器跳到 localhost 打不开？'));
    fireEvent.change(within(dialog).getByLabelText('回调地址'), { target: { value: 'http://localhost:1455/auth/callback?code=x' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交回调地址' }));
    await flush();
    expect(screen.queryByRole('dialog', { name: '登录 example' })).toBeNull();
    expect(screen.getByText('这次操作没有成功，或没能确认。请先刷新列表核对；还不对，就在 Magpie 里修改，或更新 Magpie 后再试。')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    await advance(10000);
    expect(api.loginStatus).not.toHaveBeenCalled();
    expect(api.cancelLogin).not.toHaveBeenCalled();
  });

  it('cancels a login whose operation arrives after the user cancelled', async () => {
    let answer!: (value: LoginFlow) => void;
    const api = fakeApi({ beginLogin: vi.fn(() => new Promise<LoginFlow>((resolve) => { answer = resolve; })) });
    const dialog = await startLogin(api);
    fireEvent.keyDown(dialog, { key: 'Escape' });
    await flush();
    expect(api.cancelLogin).not.toHaveBeenCalled();
    await act(async () => { answer(waiting); });
    expect(api.cancelLogin).toHaveBeenCalledTimes(1);
    expect(api.cancelLogin).toHaveBeenCalledWith('op-1');
    await advance(4000);
    expect(api.loginStatus).not.toHaveBeenCalled();
  });

  it('cancels a login whose operation arrives after the page unmounted', async () => {
    let answer!: (value: LoginFlow) => void;
    const api = fakeApi({ beginLogin: vi.fn(() => new Promise<LoginFlow>((resolve) => { answer = resolve; })) });
    await startLogin(api);
    cleanup();
    await act(async () => { answer(waiting); });
    expect(api.cancelLogin).toHaveBeenCalledTimes(1);
    expect(api.cancelLogin).toHaveBeenCalledWith('op-1');
  });

  it('does not cancel when a superseded start answers with a finished login', async () => {
    let answer!: (value: LoginFlow) => void;
    const api = fakeApi({ beginLogin: vi.fn(() => new Promise<LoginFlow>((resolve) => { answer = resolve; })) });
    const dialog = await startLogin(api);
    fireEvent.keyDown(dialog, { key: 'Escape' });
    await flush();
    await act(async () => { answer(flow('done')); });
    expect(api.cancelLogin).not.toHaveBeenCalled();
  });

  it('treats Esc as cancel while running and sends the cancel once', async () => {
    const api = fakeApi();
    const dialog = await startLogin(api);
    fireEvent.keyDown(dialog, { key: 'Escape' });
    await flush();
    expect(api.cancelLogin).toHaveBeenCalledTimes(1);
    expect(api.cancelLogin).toHaveBeenCalledWith('op-1');
    await advance(4000);
    expect(api.loginStatus).not.toHaveBeenCalled();
  });

  it('sends one cancel without waiting when the page unmounts mid-flow', async () => {
    const api = fakeApi({ cancelLogin: vi.fn(() => new Promise<undefined>(() => undefined)) });
    await startLogin(api);
    cleanup();
    expect(api.cancelLogin).toHaveBeenCalledTimes(1);
    await advance(4000);
    expect(api.loginStatus).not.toHaveBeenCalled();
  });

  it('hands over a pasted callback address and clears the field', async () => {
    const api = fakeApi();
    const dialog = await startLogin(api);
    fireEvent.click(within(dialog).getByText('浏览器跳到 localhost 打不开？'));
    const input = within(dialog).getByLabelText('回调地址') as HTMLInputElement;
    expect(input.type).toBe('password');
    fireEvent.change(input, { target: { value: 'http://localhost:1455/auth/callback?code=x' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交回调地址' }));
    expect(input.value).toBe('');
    await flush();
    expect(api.submitCallback).toHaveBeenCalledWith('op-1', 'http://localhost:1455/auth/callback?code=x');
    expect(within(dialog).getByText('已登录 example。新账号已加入列表。')).toBeInTheDocument();
  });

  it.each(['claude', 'claudecode'])('asks to finish a %s sign-in on the Magpie computer and takes no address', async (provider) => {
    const dialog = await startLogin(fakeApi(), provider);
    expect(within(dialog).getByText('请在装了 Magpie 的那台电脑上完成登录')).toBeInTheDocument();
    expect(within(dialog).getByText('magpie accounts add claude')).toBeInTheDocument();
    expect(within(dialog).queryByLabelText('回调地址')).toBeNull();
    expect(within(dialog).queryByRole('button', { name: '提交回调地址' })).toBeNull();
    expect(within(dialog).queryByText('浏览器跳到 localhost 打不开？')).toBeNull();
    expect(within(dialog).queryByText('在另一台电脑上登录…')).toBeNull();
  });

  it('keeps the address field for other providers and says where the one-time code goes', async () => {
    const dialog = await startLogin(fakeApi(), 'codex');
    expect(within(dialog).getByLabelText('回调地址')).toBeInTheDocument();
    expect(within(dialog).getByText('一次性登录码只转给本机的 Magpie，不保存、不进日志')).toBeInTheDocument();
    expect(within(dialog).queryByText('magpie accounts add claude')).toBeNull();
    expect(within(dialog).getByText('在另一台电脑上登录…')).toBeInTheDocument();
  });

  it('names the local command when the daemon refuses an address for a Claude sign-in', async () => {
    const api = fakeApi({
      submitCallback: vi.fn(async () => {
        throw new ProviderRequestError('MODEL_CONFIGURATION_CONFLICT', 'callback', 'dispatched');
      }),
    });
    const dialog = await startLogin(api);
    fireEvent.click(within(dialog).getByText('浏览器跳到 localhost 打不开？'));
    fireEvent.change(within(dialog).getByLabelText('回调地址'), { target: { value: 'http://localhost:1455/auth/callback?code=x' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交回调地址' }));
    await flush();
    expect(within(dialog).getByText('请在装了 Magpie 的那台电脑上完成登录：运行 magpie accounts add claude')).toBeInTheDocument();
  });

  it('asks to start again when the sign-in has expired or cannot be recognised', async () => {
    const api = fakeApi({
      submitCallback: vi.fn(async () => {
        throw new ProviderRequestError('TARGET_NOT_FOUND', 'callback', 'dispatched');
      }),
    });
    const dialog = await startLogin(api);
    fireEvent.click(within(dialog).getByText('浏览器跳到 localhost 打不开？'));
    fireEvent.change(within(dialog).getByLabelText('回调地址'), { target: { value: 'http://localhost:1455/auth/callback?code=x' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交回调地址' }));
    await flush();
    expect(within(dialog).getByText('这次登录已过期，或认不出是哪个程序的登录。请重新开始登录，或在终端里登录。')).toBeInTheDocument();
    expect(within(dialog).queryByText(/不认识这个 provider/)).not.toBeInTheDocument();
  });

  it('refuses a callback address that is not http(s) without sending it', async () => {
    const api = fakeApi();
    const dialog = await startLogin(api);
    fireEvent.click(within(dialog).getByText('浏览器跳到 localhost 打不开？'));
    fireEvent.change(within(dialog).getByLabelText('回调地址'), { target: { value: 'file:///etc/passwd' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交回调地址' }));
    await flush();
    expect(api.submitCallback).not.toHaveBeenCalled();
    expect(within(dialog).getByText(/回调地址要以 http/)).toBeInTheDocument();
  });
});
