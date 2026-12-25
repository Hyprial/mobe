/**
 * Decision record (GUI rework P4 layer A, 2026-12-09): a key is read from an uncontrolled password field, the
 * field is cleared, and only then is the key sent. The key never reaches React-rendered text, a toast, the
 * browser store or a refill after a failure.
 * Review 2026-12-09: the pasted callback address carries a login code, so it gets the same checks plus the
 * console and the address bar.
 */
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  ProviderKeysView,
  ProviderRequestError,
  useProviderKeysController,
  type LoginFlow,
  type ProviderAccountsApi,
} from '../../../src/features/model';
import { renderWithNotifications } from '../../support/notify-harness';

const SECRET = 'sk-hygiene-7f3a9c';

function Page({ api }: { readonly api: ProviderAccountsApi }) {
  const { model, actions } = useProviderKeysController(api);
  return <ProviderKeysView model={model} actions={actions} />;
}

const CALLBACK = 'http://localhost:1455/auth/callback?code=cb-hygiene-91e4&state=s1';
const historyLength = window.history.length;

afterEach(() => { localStorage.clear(); sessionStorage.clear(); vi.restoreAllMocks(); });

function watchConsole(): () => string {
  const spies = (['log', 'info', 'warn', 'error', 'debug'] as const).map((name) => vi.spyOn(console, name).mockImplementation(() => undefined));
  return () => spies.flatMap((spy) => spy.mock.calls.flat().map((arg) => String(arg))).join('\n');
}

async function submitCallback(api: ProviderAccountsApi) {
  renderWithNotifications(<Page api={api} />);
  fireEvent.click(await screen.findByRole('button', { name: '添加' }));
  const add = await screen.findByRole('dialog', { name: '添加 provider' });
  fireEvent.click(within(add).getByRole('tab', { name: '账号登录' }));
  fireEvent.change(within(add).getByLabelText('Provider 名'), { target: { value: 'example' } });
  fireEvent.click(within(add).getByRole('button', { name: '开始登录' }));
  const dialog = await screen.findByRole('dialog', { name: '登录 example' });
  fireEvent.click(await within(dialog).findByText('浏览器跳到 localhost 打不开？'));
  const input = within(dialog).getByLabelText('回调地址') as HTMLInputElement;
  fireEvent.change(input, { target: { value: CALLBACK } });
  fireEvent.click(within(dialog).getByRole('button', { name: '提交回调地址' }));
  return { dialog, input };
}

const waiting: LoginFlow = { operationId: 'op-1', state: 'waiting', userCode: 'AB-CD', verificationUrl: 'https://example.test/device' };

function loginApi(submit: ProviderAccountsApi['submitCallback']): ProviderAccountsApi {
  return {
    list: vi.fn(async () => []),
    beginLogin: vi.fn(async () => waiting),
    loginStatus: vi.fn(async () => waiting),
    submitCallback: submit,
    cancelLogin: vi.fn(async () => undefined),
  };
}

function storageText(): string {
  const all: string[] = [];
  for (const store of [localStorage, sessionStorage]) {
    for (let i = 0; i < store.length; i += 1) all.push(store.getItem(store.key(i)!) ?? '');
  }
  return all.join('\n');
}

async function submitKey(api: ProviderAccountsApi) {
  renderWithNotifications(<Page api={api} />);
  fireEvent.click(await screen.findByRole('button', { name: '添加' }));
  const dialog = await screen.findByRole('dialog', { name: '添加 provider' });
  const input = within(dialog).getByLabelText('Key') as HTMLInputElement;
  expect(input.type).toBe('password');
  expect(input.getAttribute('autocomplete')).toBe('new-password');
  expect(input.getAttribute('spellcheck')).toBe('false');
  fireEvent.change(within(dialog).getByLabelText('Provider 名'), { target: { value: 'openai' } });
  fireEvent.change(input, { target: { value: SECRET } });
  fireEvent.click(within(dialog).getByRole('button', { name: '保存 Key' }));
  return { dialog, input };
}

describe('key secrecy', () => {
  it('clears the field before the request settles and never renders the key', async () => {
    let seenValue: string | undefined;
    let release: () => void = () => undefined;
    const api: ProviderAccountsApi = {
      list: vi.fn(async () => []),
      importKey: vi.fn(() => {
        seenValue = (screen.getByLabelText('Key') as HTMLInputElement).value;
        return new Promise<undefined>((resolve) => { release = () => resolve(undefined); });
      }),
    };
    await submitKey(api);
    await waitFor(() => expect(api.importKey).toHaveBeenCalledTimes(1));
    expect(seenValue).toBe('');
    expect(document.body.innerHTML).not.toContain(SECRET);
    release();
    expect(await screen.findByText('Key 已交给本机网关保存')).toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain(SECRET);
    expect(storageText()).not.toContain(SECRET);
  });

  it('does not refill the field after a failure', async () => {
    const api: ProviderAccountsApi = {
      list: vi.fn(async () => []),
      importKey: vi.fn(async () => { throw new ProviderRequestError('INVALID_ARGUMENT', 'import-key', 'dispatched'); }),
    };
    const { dialog, input } = await submitKey(api);
    expect(await within(dialog).findByText('请粘贴一把完整的 Key（不含空格或换行）。')).toBeInTheDocument();
    expect(input.value).toBe('');
    expect(document.body.innerHTML).not.toContain(SECRET);
    expect(storageText()).not.toContain(SECRET);
  });

  it('writes the key to no console and no address', async () => {
    const consoleText = watchConsole();
    const before = window.location.href;
    const api: ProviderAccountsApi = {
      list: vi.fn(async () => []),
      importKey: vi.fn(async () => { throw new ProviderRequestError('NETWORK_ERROR', 'import-key', 'unknown'); }),
    };
    await submitKey(api);
    expect(await screen.findByText('这次操作没有成功，或没能确认。请先刷新列表核对；还不对，就在 Magpie 里修改，或更新 Magpie 后再试。')).toBeInTheDocument();
    expect(consoleText()).not.toContain(SECRET);
    expect(window.location.href).toBe(before);
    expect(window.history.length).toBeLessThanOrEqual(historyLength);
  });

  it('does not send an empty key', async () => {
    const api: ProviderAccountsApi = { list: vi.fn(async () => []), importKey: vi.fn(async () => undefined) };
    renderWithNotifications(<Page api={api} />);
    fireEvent.click(await screen.findByRole('button', { name: '添加' }));
    const dialog = await screen.findByRole('dialog', { name: '添加 provider' });
    fireEvent.change(within(dialog).getByLabelText('Provider 名'), { target: { value: 'openai' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Key' }));
    expect(await within(dialog).findByText('请粘贴一把完整的 Key（不含空格或换行）。')).toBeInTheDocument();
    expect(api.importKey).not.toHaveBeenCalled();
  });

  it('clears the key field when canceling the dialog or switching tabs', async () => {
    const api: ProviderAccountsApi = {
      list: vi.fn(async () => []),
      importKey: vi.fn(async () => undefined),
      beginLogin: vi.fn(async () => waiting),
      loginStatus: vi.fn(async () => waiting),
    };
    renderWithNotifications(<Page api={api} />);
    fireEvent.click(await screen.findByRole('button', { name: '添加' }));
    const dialog = await screen.findByRole('dialog', { name: '添加 provider' });
    const input = within(dialog).getByLabelText('Key') as HTMLInputElement;
    fireEvent.change(input, { target: { value: SECRET } });
    fireEvent.click(within(dialog).getByRole('tab', { name: '账号登录' }));
    expect(input.value).toBe('');
    fireEvent.click(within(dialog).getByRole('tab', { name: 'API Key' }));
    const inputAgain = within(dialog).getByLabelText('Key') as HTMLInputElement;
    expect(inputAgain.value).toBe('');
    fireEvent.change(inputAgain, { target: { value: SECRET } });
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    expect(inputAgain.value).toBe('');
    expect(document.body.innerHTML).not.toContain(SECRET);
  });
});

describe('callback address secrecy', () => {
  it('clears the field before sending and writes the address to no page, store, console or address bar', async () => {
    const consoleText = watchConsole();
    const before = window.location.href;
    let seenValue: string | undefined;
    const api = loginApi(vi.fn(async () => {
      seenValue = (screen.getByLabelText('回调地址') as HTMLInputElement).value;
      return { ...waiting, state: 'done' as const };
    }));
    await submitCallback(api);
    expect(await screen.findByText('已登录 example。新账号已加入列表。')).toBeInTheDocument();
    expect(api.submitCallback).toHaveBeenCalledWith('op-1', CALLBACK);
    expect(seenValue).toBe('');
    expect(document.body.innerHTML).not.toContain('cb-hygiene-91e4');
    expect(storageText()).not.toContain('cb-hygiene-91e4');
    expect(consoleText()).not.toContain('cb-hygiene-91e4');
    expect(window.location.href).toBe(before);
    expect(window.history.length).toBeLessThanOrEqual(historyLength);
  });

  it('does not refill the field after a refused callback', async () => {
    const consoleText = watchConsole();
    const api = loginApi(vi.fn(async () => { throw new ProviderRequestError('INVALID_ARGUMENT', 'callback', 'dispatched'); }));
    const { dialog, input } = await submitCallback(api);
    await waitFor(() => expect(api.submitCallback).toHaveBeenCalledTimes(1));
    expect(await within(dialog).findByText('回调地址要以 http:// 或 https:// 开头，且不超过 16384 字节。')).toBeInTheDocument();
    expect(input.value).toBe('');
    expect(document.body.innerHTML).not.toContain('cb-hygiene-91e4');
    expect(storageText()).not.toContain('cb-hygiene-91e4');
    expect(consoleText()).not.toContain('cb-hygiene-91e4');
  });

  it('clears the callback field when canceling the login', async () => {
    const api = loginApi(vi.fn(async () => ({ ...waiting, state: 'done' as const })));
    renderWithNotifications(<Page api={api} />);
    fireEvent.click(await screen.findByRole('button', { name: '添加' }));
    const add = await screen.findByRole('dialog', { name: '添加 provider' });
    fireEvent.click(within(add).getByRole('tab', { name: '账号登录' }));
    fireEvent.change(within(add).getByLabelText('Provider 名'), { target: { value: 'example' } });
    fireEvent.click(within(add).getByRole('button', { name: '开始登录' }));
    const dialog = await screen.findByRole('dialog', { name: '登录 example' });
    fireEvent.click(await within(dialog).findByText('浏览器跳到 localhost 打不开？'));
    const input = within(dialog).getByLabelText('回调地址') as HTMLInputElement;
    fireEvent.change(input, { target: { value: CALLBACK } });
    fireEvent.click(within(dialog).getByRole('button', { name: '取消登录' }));
    expect(input.value).toBe('');
    expect(document.body.innerHTML).not.toContain('cb-hygiene-91e4');
  });
});
