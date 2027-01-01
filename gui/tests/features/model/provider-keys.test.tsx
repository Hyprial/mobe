/**
 * Decision record (GUI rework P4 layer A, 2026-12-09): the Key page is driven through its controller and view the
 * way the route mounts them. A read failure is never drawn as an empty list; an unknown write outcome latches the
 * add button until a list read succeeds; a port the catalog does not admit draws no control, and a call refused
 * at runtime keeps the control and says so on use (§4.7).
 */
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { connectContractMock } from '../../../src/dev/contract-mock/index.ts';
import {
  createProviderAccountsApi,
  ProviderKeysView,
  ProviderRequestError,
  useProviderKeysController,
  type ProviderAccountsApi,
  type ProviderEntry,
} from '../../../src/features/model';
import { expectUnavailableToast, renderWithNotifications } from '../../support/notify-harness';

function Page({ api }: { readonly api: ProviderAccountsApi }) {
  const { model, actions } = useProviderKeysController(api);
  return <ProviderKeysView model={model} actions={actions} />;
}

const openai: ProviderEntry = {
  provider: 'openai',
  enabled: true,
  accounts: [{ accountId: 'acct-1', enabled: true }],
  keys: [{ keyId: 'key-1', enabled: true }],
};

function fakeApi(entries: ProviderEntry[] = [openai], overrides: Partial<ProviderAccountsApi> = {}) {
  return {
    list: vi.fn(async () => entries),
    importKey: vi.fn(async () => undefined),
    beginLogin: vi.fn(async () => ({ operationId: 'op', state: 'waiting' as const, userCode: 'AB-CD', verificationUrl: 'https://example.test/device' })),
    loginStatus: vi.fn(async () => ({ operationId: 'op', state: 'waiting' as const, userCode: 'AB-CD', verificationUrl: 'https://example.test/device' })),
    submitCallback: vi.fn(async () => ({ operationId: 'op', state: 'done' as const, userCode: null, verificationUrl: null })),
    cancelLogin: vi.fn(async () => undefined),
    removeCredential: vi.fn(async () => undefined),
    ...overrides,
  } satisfies ProviderAccountsApi;
}

const failure = (code: string, action: ProviderRequestError['action'], dispatch: ProviderRequestError['dispatch'] = 'dispatched') =>
  new ProviderRequestError(code, action, dispatch);

async function openAddDialog() {
  const add = await screen.findByRole('button', { name: '添加' });
  await waitFor(() => expect(add).toBeEnabled());
  fireEvent.click(add);
  return screen.findByRole('dialog', { name: '添加 provider' });
}

function typeKey(dialog: HTMLElement, provider: string, secret: string) {
  fireEvent.change(within(dialog).getByLabelText('Provider 名'), { target: { value: provider } });
  fireEvent.change(within(dialog).getByLabelText('Key'), { target: { value: secret } });
}

describe('provider list', () => {
  it('opens an inline catalog in Magpie order and keeps the search on return from a key form', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success' });
    const api = createProviderAccountsApi({ client: bootstrap.connection.client, methodAccess: bootstrap.connection.methodAccess })!;
    renderWithNotifications(<Page api={api} />);
    fireEvent.click(await screen.findByRole('button', { name: '添加供应商' }));
    const sheet = await screen.findByRole('region', { name: '添加供应商' });
    expect(within(sheet).getByRole('heading', { name: '订阅' })).toBeVisible();
    expect(within(sheet).getByRole('heading', { name: '供应商' })).toBeVisible();
    const search = within(sheet).getByRole('searchbox');
    fireEvent.change(search, { target: { value: 'API' } });
    const preset = within(sheet).getByRole('button', { name: /Example API/ });
    expect(within(preset).getByAltText('')).toHaveAttribute('src', expect.stringContaining('deepseek-color'));
    fireEvent.click(preset);
    const dialog = await screen.findByRole('dialog', { name: 'Example API' });
    expect(within(dialog).getByLabelText('API 密钥')).toHaveAttribute('type', 'password');
    fireEvent.click(within(dialog).getByRole('button', { name: '返回' }));
    expect(within(await screen.findByRole('region', { name: '添加供应商' })).getByRole('searchbox')).toHaveValue('API');
  });

  it('masks account references and keeps multi-selection independent of enable switches', async () => {
    const entries = [openai, { ...openai, provider: 'second' }];
    const api = fakeApi(entries, {
      catalog: async () => ({
        choices: [], capabilities: [],
        directory: {
          providers: entries.map(({ provider }) => ({ provider, name: provider, host: 'local', subscription: true })),
          presets: [],
        },
      }),
    });
    renderWithNotifications(<Page api={api} />);
    fireEvent.click(await screen.findByRole('button', { name: '选择' }));
    fireEvent.click(screen.getByRole('checkbox', { name: '选择 openai' }));
    expect(screen.getByText('已选择 1 个供应商')).toBeVisible();
    expect(screen.queryByRole('switch')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '完成' }));
    fireEvent.click(screen.getByRole('button', { name: '账号打码' }));
    expect(screen.queryByText(/local/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /openai/ }));
    expect(screen.getByRole('dialog')).toHaveTextContent('模型列表未知');
    expect(screen.getByRole('dialog')).not.toHaveTextContent('acct-1');
    expect(screen.getByRole('dialog')).not.toHaveTextContent('key-1');
    expect(api.list).toHaveBeenCalledTimes(1);
  });

  it('opens the configured provider by its title with model limits and ordered fallback', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success', cases: { 'user.provider.catalog': 'directory' } });
    const api = createProviderAccountsApi({ client: bootstrap.connection.client, methodAccess: bootstrap.connection.methodAccess })!;
    renderWithNotifications(<Page api={api} />);
    const row = await screen.findByRole('button', { name: /Example API/ });
    expect(row).toHaveTextContent('1 个模型');
    fireEvent.change(screen.getByRole('searchbox', { name: '搜索已配置的服务商' }), { target: { value: 'API' } });
    expect(row).toBeInTheDocument();
    fireEvent.click(row);
    const detail = await screen.findByRole('dialog', { name: 'Example API' });
    expect(within(detail).getByText('example')).toBeVisible();
    expect(within(detail).getByText('demo')).toBeVisible();
    expect(detail).toHaveTextContent('8,192');
    expect(detail).toHaveTextContent('group/work');
    expect(within(detail).getByRole('switch', { name: /切换 example 启用状态/ })).toBeChecked();
    fireEvent.keyDown(document, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(screen.getByRole('button', { name: '添加供应商' })).toBeEnabled();
  });

  it('shows what the Contract Mock lists and expands a provider to its credentials', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success', cases: { 'user.provider.catalog': 'accepted' } });
    const api = createProviderAccountsApi({ client: bootstrap.connection.client, methodAccess: bootstrap.connection.methodAccess })!;
    renderWithNotifications(<Page api={api} />);
    expect(await screen.findByText(/所有 Agent 共用下面的账号和 Key/)).toBeInTheDocument();
    const row = await screen.findByRole('button', { name: /example/ });
    const logo = within(row).getByAltText('');
    expect(logo.getAttribute('src')).toContain('deepseek-color');
    expect(row).not.toHaveAccessibleName(/deepseek/i);
    fireEvent.error(logo);
    expect(within(row).getByText('E')).toBeInTheDocument();
    expect(row.querySelector('img')).toBeNull();
    expect(row).toHaveAttribute('aria-expanded', 'false');
    expect(row).toHaveTextContent('账号登录 0 · Key 1');
    fireEvent.click(row);
    expect(row).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('sample-key-id')).toBeInTheDocument();
  });

  it.each([undefined, 'unknown-vendor', '../kimi', 'file:abcdef0123456789.png', 'data:image/svg+xml,bad'])(
    'keeps the initial without requesting an image for %s',
    async (icon) => {
      const entry = { ...openai, icon };
      renderWithNotifications(<Page api={fakeApi([entry])} />);
      const row = await screen.findByRole('button', { name: /openai/ });
      expect(within(row).getByText('O')).toBeInTheDocument();
      expect(row.querySelector('img')).toBeNull();
    },
  );

  it('says the list is empty only when the read succeeded with no provider', async () => {
    renderWithNotifications(<Page api={fakeApi([])} />);
    expect(await screen.findByText('添加一个账号登录或 API Key。账号和 Key 属于这台设备，本机所有 Agent 共用。')).toBeInTheDocument();
  });

  it('draws a read failure as unknown, never as empty, and reads again on request', async () => {
    const api = fakeApi([openai], { list: vi.fn().mockRejectedValueOnce(failure('DAEMON_ERROR', 'list')).mockResolvedValue([openai]) });
    renderWithNotifications(<Page api={api} />);
    expect(await screen.findByText('读取失败，列表状态未知')).toBeInTheDocument();
    expect(screen.queryByText(/还没有本机模型账号/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '重新读取' }));
    expect(await screen.findByRole('button', { name: /openai/ })).toBeInTheDocument();
  });

  it('names a silent model service and a caller who may not manage providers', async () => {
    const { unmount } = renderWithNotifications(<Page api={fakeApi([], { list: vi.fn(async () => { throw failure('SERVICE_UNAVAILABLE', 'list'); }) })} />);
    expect(await screen.findByText(/模型网关 Magpie 没有响应/)).toBeInTheDocument();
    unmount();
    renderWithNotifications(<Page api={fakeApi([], { list: vi.fn(async () => { throw failure('CALLER_NOT_AUTHORIZED', 'list'); }) })} />);
    expect(await screen.findByText('当前身份不能管理本机模型账号。')).toBeInTheDocument();
  });
});

describe('adding a key', () => {
  it('hands the key to the gateway with create-only intent for a new provider, toasts, refreshes and expands that provider', async () => {
    const list = vi.fn<ProviderAccountsApi['list']>().mockResolvedValueOnce([]).mockResolvedValue([{ ...openai, accounts: [] }]);
    const api = fakeApi([], { list });
    renderWithNotifications(<Page api={api} />);
    const dialog = await openAddDialog();
    expect(within(dialog).queryByRole('checkbox')).toBeNull();
    typeKey(dialog, 'openai', 'sk-test-0001');
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Key' }));
    await waitFor(() => expect(api.importKey).toHaveBeenCalledWith({ provider: 'openai', secret: 'sk-test-0001', createOnly: true }));
    expect(await screen.findByText('Key 已交给本机网关保存')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '添加 provider' })).toBeNull());
    expect(await screen.findByRole('button', { name: /openai/ })).toHaveAttribute('aria-expanded', 'true');
  });

  it('keeps the dialog open with the revised conflict advice and renders no checkbox', async () => {
    const api = fakeApi([], { importKey: vi.fn().mockRejectedValueOnce(failure('MODEL_CONFIGURATION_CONFLICT', 'import-key')) });
    renderWithNotifications(<Page api={api} />);
    const dialog = await openAddDialog();
    expect(within(dialog).queryByRole('checkbox')).toBeNull();
    typeKey(dialog, 'openai', 'sk-test-0002');
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Key' }));
    expect(await within(dialog).findByText('这个 provider 已存在，未重复新建。请刷新列表后，在已有 provider 下点击「再添加一把 Key」追加。')).toBeInTheDocument();
    expect(within(dialog).queryByText(/勾选/)).toBeNull();
  });

  it('handles a manually typed existing provider id explicitly as append without surprise', async () => {
    const api = fakeApi([openai]);
    renderWithNotifications(<Page api={api} />);
    const dialog = await openAddDialog();
    const nameInput = within(dialog).getByLabelText('Provider 名');
    fireEvent.change(nameInput, { target: { value: 'openai' } });
    expect(within(dialog).getByText(/列表中已有这个 provider/)).toBeInTheDocument();
    expect(within(dialog).getByText(/原有 Key/)).toBeInTheDocument();
    fireEvent.change(nameInput, { target: { value: 'anthropic' } });
    expect(within(dialog).getByText(/将新建这个 provider/)).toBeInTheDocument();
    fireEvent.change(nameInput, { target: { value: 'openai' } });
    fireEvent.change(within(dialog).getByLabelText('Key'), { target: { value: 'sk-test-0003' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Key' }));
    await waitFor(() => expect(api.importKey).toHaveBeenCalledWith({ provider: 'openai', secret: 'sk-test-0003', createOnly: false }));
  });

  it('sends createOnly:true for explicit new:true preset intent even if the provider is already listed', async () => {
    const api = fakeApi([openai]);
    function WithNewPreset() {
      const { model, actions } = useProviderKeysController(api);
      return (
        <>
          <button type="button" onClick={() => actions.onOpenAdd?.({ provider: 'openai', method: 'api-key', new: true })}>
            新建预设
          </button>
          <ProviderKeysView model={model} actions={actions} />
        </>
      );
    }
    renderWithNotifications(<WithNewPreset />);
    expect(await screen.findByRole('button', { name: /openai/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '新建预设' }));
    const dialog = await screen.findByRole('dialog', { name: '添加 provider' });
    expect(within(dialog).getByLabelText('Provider 名')).toHaveValue('openai');
    expect(within(dialog).getByText(/将新建这个 provider/)).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText('Key'), { target: { value: 'sk-test-new' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Key' }));
    await waitFor(() => expect(api.importKey).toHaveBeenCalledWith({ provider: 'openai', secret: 'sk-test-new', createOnly: true }));
  });

  it('omits new on the wire when appending from an existing row and sends new:true for new preset intent', async () => {
    const login = Object.assign(vi.fn(async (_params: Record<string, unknown>) => ({ provider: 'openai', state: 'ready' })), {
      status: vi.fn(async () => ({ operationId: 'op', state: 'waiting' as const })),
      callback: vi.fn(async () => ({ operationId: 'op', state: 'done' as const })),
      cancel: vi.fn(async () => ({ accepted: true as const, operationId: 'op' })),
    });
    const client = {
      user: {
        provider: {
          list: vi.fn(async () => ({ providers: [openai] })),
          login,
          logout: vi.fn(async () => ({ provider: 'openai', state: 'removed' as const })),
        },
      },
    };
    const api = createProviderAccountsApi({ client: client as never })!;
    function WithPreset() {
      const { model, actions } = useProviderKeysController(api);
      return (
        <>
          <button type="button" onClick={() => actions.onOpenAdd?.({ provider: 'anthropic', method: 'api-key', new: true })}>
            新建预设
          </button>
          <ProviderKeysView model={model} actions={actions} />
        </>
      );
    }
    renderWithNotifications(<WithPreset />);
    fireEvent.click(await screen.findByRole('button', { name: /openai/ }));
    fireEvent.click(screen.getByRole('button', { name: '再添加一把 Key' }));
    const appendDialog = await screen.findByRole('dialog', { name: '添加 provider' });
    fireEvent.change(within(appendDialog).getByLabelText('Key'), { target: { value: 'sk-append-1' } });
    fireEvent.click(within(appendDialog).getByRole('button', { name: '保存 Key' }));
    await waitFor(() => expect(login).toHaveBeenCalledTimes(1));
    const firstPayload = login.mock.calls[0]?.[0];
    expect(firstPayload).toEqual({ provider: 'openai', kind: 'api-key', secret: 'sk-append-1' });
    expect(firstPayload && 'new' in firstPayload).toBe(false);
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '添加 provider' })).toBeNull());
    fireEvent.click(screen.getByRole('button', { name: '新建预设' }));
    const newDialog = await screen.findByRole('dialog', { name: '添加 provider' });
    fireEvent.change(within(newDialog).getByLabelText('Key'), { target: { value: 'sk-create-1' } });
    fireEvent.click(within(newDialog).getByRole('button', { name: '保存 Key' }));
    await waitFor(() => expect(login).toHaveBeenCalledTimes(2));
    expect(login.mock.calls[1]?.[0]).toEqual({ provider: 'anthropic', kind: 'api-key', secret: 'sk-create-1', new: true });
  });

  it('refuses a provider name outside the contract pattern before sending', async () => {
    const api = fakeApi([]);
    renderWithNotifications(<Page api={api} />);
    const dialog = await openAddDialog();
    typeKey(dialog, 'has space', 'sk-test-0004');
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Key' }));
    expect(await within(dialog).findByText(/Provider 名只能/)).toBeInTheDocument();
    expect(api.importKey).not.toHaveBeenCalled();
  });

  it('latches after an unknown outcome until a list read succeeds', async () => {
    const api = fakeApi([openai], { importKey: vi.fn(async () => { throw failure('NETWORK_ERROR', 'import-key', 'unknown'); }) });
    renderWithNotifications(<Page api={api} />);
    const dialog = await openAddDialog();
    typeKey(dialog, 'openai', 'sk-test-0005');
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Key' }));
    expect(await screen.findByText('这次操作没有成功，或没能确认。请先刷新列表核对；还不对，就在 Magpie 里修改，或更新 Magpie 后再试。')).toBeInTheDocument();
    expect(screen.queryByRole('dialog', { name: '添加 provider' })).toBeNull();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: '刷新列表' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '添加' })).toBeEnabled());
    expect(screen.queryByText('这次操作没有成功，或没能确认。请先刷新列表核对；还不对，就在 Magpie 里修改，或更新 Magpie 后再试。')).toBeNull();
  });
});

describe('removing a credential', () => {
  it('states the impact, removes on confirm and refreshes', async () => {
    const api = fakeApi();
    renderWithNotifications(<Page api={api} />);
    fireEvent.click(await screen.findByRole('button', { name: /openai/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Key key-1 操作菜单' }));
    fireEvent.click(within(screen.getByRole('menu', { name: 'Key key-1 操作菜单' })).getByRole('menuitem', { name: '删除 Key' }));
    const dialog = await screen.findByRole('dialog', { name: '删除 Key' });
    expect(dialog).toHaveTextContent('使用 openai 的 Agent 会改用其余 1 个已启用的账号或 Key。');
    fireEvent.click(within(dialog).getByRole('button', { name: '删除 Key' }));
    await waitFor(() => expect(api.removeCredential).toHaveBeenCalledWith('openai', { kind: 'key', id: 'key-1' }));
    await waitFor(() => expect(api.list).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole('dialog', { name: '删除 Key' })).toBeNull();
  });

  it('keeps the dialog open on the last-key conflict and refreshes when the target is gone', async () => {
    const api = fakeApi([openai], {
      removeCredential: vi.fn()
        .mockRejectedValueOnce(failure('MODEL_CONFIGURATION_CONFLICT', 'remove'))
        .mockRejectedValueOnce(failure('TARGET_NOT_FOUND', 'remove')),
    });
    renderWithNotifications(<Page api={api} />);
    fireEvent.click(await screen.findByRole('button', { name: /openai/ }));
    fireEvent.click(screen.getByRole('button', { name: '账号登录 acct-1 操作菜单' }));
    fireEvent.click(within(screen.getByRole('menu', { name: '账号登录 acct-1 操作菜单' })).getByRole('menuitem', { name: '退出账号' }));
    const dialog = await screen.findByRole('dialog', { name: '退出账号' });
    fireEvent.click(within(dialog).getByRole('button', { name: '退出账号' }));
    expect(await within(dialog).findByText('这是正在使用的最后一把 Key。请先启用另一把，再删除它。')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: '退出账号' }));
    expect(await screen.findByText('这个账号或 Key 已经不存在，列表已刷新。')).toBeInTheDocument();
    await waitFor(() => expect(api.list).toHaveBeenCalledTimes(2));
  });
});

describe('writes that answer after the page went away', () => {
  it('reads nothing after a key save that answers once the page is gone', async () => {
    let answer!: () => void;
    const api = fakeApi([openai], { importKey: vi.fn(() => new Promise<undefined>((resolve) => { answer = () => resolve(undefined); })) });
    const { unmount } = renderWithNotifications(<Page api={api} />);
    const dialog = await openAddDialog();
    typeKey(dialog, 'openai', 'sk-test-0007');
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Key' }));
    await waitFor(() => expect(api.importKey).toHaveBeenCalledTimes(1));
    unmount();
    await act(async () => { answer(); });
    expect(api.list).toHaveBeenCalledTimes(1);
  });

  it('reads nothing after a removal that answers once the page is gone', async () => {
    let answer!: () => void;
    const api = fakeApi([openai], { removeCredential: vi.fn(() => new Promise<undefined>((resolve) => { answer = () => resolve(undefined); })) });
    const { unmount } = renderWithNotifications(<Page api={api} />);
    fireEvent.click(await screen.findByRole('button', { name: /openai/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Key key-1 操作菜单' }));
    fireEvent.click(within(screen.getByRole('menu', { name: 'Key key-1 操作菜单' })).getByRole('menuitem', { name: '删除 Key' }));
    fireEvent.click(within(await screen.findByRole('dialog', { name: '删除 Key' })).getByRole('button', { name: '删除 Key' }));
    await waitFor(() => expect(api.removeCredential).toHaveBeenCalledTimes(1));
    unmount();
    await act(async () => { answer(); });
    expect(api.list).toHaveBeenCalledTimes(1);
  });

  it('does not read the old connection after a key save that answers once the connection changed', async () => {
    let answer!: () => void;
    const first = fakeApi([openai], { importKey: vi.fn(() => new Promise<undefined>((resolve) => { answer = () => resolve(undefined); })) });
    const second = fakeApi([{ ...openai, provider: 'other' }]);
    function Switchable() {
      const [api, setApi] = useState<ProviderAccountsApi>(first);
      return (
        <>
          <button type="button" onClick={() => setApi(second)}>换连接</button>
          <Page api={api} />
        </>
      );
    }
    renderWithNotifications(<Switchable />);
    const dialog = await openAddDialog();
    typeKey(dialog, 'openai', 'sk-test-0008');
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Key' }));
    await waitFor(() => expect(first.importKey).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: '换连接' }));
    expect(await screen.findByRole('button', { name: /other/ })).toBeInTheDocument();
    await act(async () => { answer(); });
    expect(first.list).toHaveBeenCalledTimes(1);
    expect(screen.queryByText('Key 已交给本机网关保存')).toBeNull();
  });
});

describe('a gateway that is not running', () => {
  it.each([
    ['SERVICE_UNAVAILABLE', '模型网关 Magpie 没有响应'],
    ['CALLER_NOT_AUTHORIZED', '没有管理本机模型账号的权限'],
    ['LOCAL_OPERATOR_REQUIRED', '没有管理本机模型账号的权限'],
    ['DAEMON_ERROR', '读取失败，列表状态未知'],
  ])('disables adding and drops the running sentence after %s', async (code, title) => {
    renderWithNotifications(<Page api={fakeApi([], { list: vi.fn(async () => { throw failure(code, 'list'); }) })} />);
    expect(await screen.findByText(title)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    expect(screen.queryByText(/所有 Agent 共用下面的账号和 Key/)).toBeNull();
  });

  it('keeps the failed-read title for a failed read only', async () => {
    const { unmount } = renderWithNotifications(<Page api={fakeApi([], { list: vi.fn(async () => { throw failure('SERVICE_UNAVAILABLE', 'list'); }) })} />);
    expect(await screen.findByText(/Magpie 可能没有安装或没有运行/)).toBeInTheDocument();
    expect(screen.queryByText('读取失败，列表状态未知')).toBeNull();
    unmount();
    renderWithNotifications(<Page api={fakeApi([], { list: vi.fn(async () => { throw failure('CALLER_NOT_AUTHORIZED', 'list'); }) })} />);
    expect(await screen.findByText('当前身份不能管理本机模型账号。')).toBeInTheDocument();
    expect(screen.queryByText('读取失败，列表状态未知')).toBeNull();
  });

  it('disables adding while the first read is pending', async () => {
    renderWithNotifications(<Page api={fakeApi([], { list: vi.fn(() => new Promise<ProviderEntry[]>(() => undefined)) })} />);
    expect(await screen.findByRole('button', { name: '添加' })).toBeDisabled();
  });
});

describe('a provider row', () => {
  it('says whether the provider is enabled and folds disabled providers until expanded', async () => {
    renderWithNotifications(<Page api={fakeApi([openai, { ...openai, provider: 'zeta', enabled: false }])} />);
    expect(await screen.findByRole('button', { name: /openai/ })).toHaveTextContent('已启用');
    expect(screen.queryByRole('button', { name: /zeta/ })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /已停用（1）/ }));
    expect(screen.getByRole('button', { name: /zeta/ })).toHaveTextContent('已停用');
  });

  it('offers another key for the same provider with pinned name, honest append note and no checkbox', async () => {
    const api = fakeApi();
    renderWithNotifications(<Page api={api} />);
    fireEvent.click(await screen.findByRole('button', { name: /openai/ }));
    fireEvent.click(screen.getByRole('button', { name: '再添加一把 Key' }));
    const dialog = await screen.findByRole('dialog', { name: '添加 provider' });
    const nameInput = within(dialog).getByLabelText('Provider 名');
    expect(nameInput).toHaveValue('openai');
    expect(nameInput).toHaveAttribute('readonly');
    fireEvent.change(nameInput, { target: { value: 'other' } });
    expect(nameInput).toHaveValue('openai');
    expect(within(dialog).getByRole('tab', { name: 'API Key' })).toHaveAttribute('aria-selected', 'true');
    expect(within(dialog).queryByRole('checkbox')).toBeNull();
    expect(within(dialog).getByText(/原有 Key 会保留/)).toBeInTheDocument();
    expect(within(dialog).getByText(/重复 Key 不会新增条目/)).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText('Key'), { target: { value: 'sk-extra-1' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Key' }));
    await waitFor(() => expect(api.importKey).toHaveBeenCalledWith({ provider: 'openai', secret: 'sk-extra-1', createOnly: false }));
  });

  it('offers another subscription login for the same provider', async () => {
    renderWithNotifications(<Page api={fakeApi()} />);
    fireEvent.click(await screen.findByRole('button', { name: /openai/ }));
    fireEvent.click(screen.getByRole('button', { name: '再登录一个账号' }));
    const dialog = await screen.findByRole('dialog', { name: '添加 provider' });
    expect(within(dialog).getByLabelText('Provider 名')).toHaveValue('openai');
    expect(within(dialog).getByRole('tab', { name: '账号登录' })).toHaveAttribute('aria-selected', 'true');
  });

  it('keeps row add entries reachable and notifies unavailable when a write port is absent', async () => {
    const { beginLogin: _b, ...rest } = fakeApi();
    renderWithNotifications(<Page api={rest} />);
    fireEvent.click(await screen.findByRole('button', { name: /openai/ }));
    expect(screen.getByRole('button', { name: '再添加一把 Key' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '再登录一个账号' }));
    expectUnavailableToast('账号登录暂不可用。');
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});

describe('ports the catalog does not admit', () => {
  it('keeps add and remove controls reachable and notifies unavailable without opening dialogs when those ports are absent', async () => {
    const { importKey: _i, beginLogin: _b, removeCredential: _r, ...rest } = fakeApi();
    renderWithNotifications(<Page api={rest} />);
    fireEvent.click(await screen.findByRole('button', { name: /openai/ }));
    fireEvent.click(screen.getByRole('button', { name: '添加' }));
    expectUnavailableToast('添加本机模型账号暂不可用。');
    expect(screen.queryByRole('dialog')).toBeNull();
    for (const close of screen.queryAllByRole('button', { name: '关闭提示' })) fireEvent.click(close);
    fireEvent.click(screen.getByRole('button', { name: 'Key key-1 操作菜单' }));
    fireEvent.click(within(screen.getByRole('menu', { name: 'Key key-1 操作菜单' })).getByRole('menuitem', { name: '删除 Key' }));
    expectUnavailableToast('删除账号或 Key暂不可用。');
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('keeps the control and notifies on use when the call is refused at runtime', async () => {
    const refused = Object.assign(failure('METHOD_NOT_FOUND', 'import-key', 'not-dispatched'), { method: 'user.provider.login' });
    const api = fakeApi([], { importKey: vi.fn(async () => { throw refused; }) });
    renderWithNotifications(<Page api={api} />);
    const dialog = await openAddDialog();
    typeKey(dialog, 'openai', 'sk-test-0006');
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '保存 Key' })); });
    await waitFor(() => expectUnavailableToast('添加 Key暂不可用。'));
    expect(screen.getByRole('button', { name: '添加' })).toBeInTheDocument();
  });
});

describe('F16.04 检查指定模型账号', () => {
  const two = { ...openai, keys: [...openai.keys, { keyId: 'key-2', enabled: true }] };
  async function expand(api: ProviderAccountsApi) {
    const page = renderWithNotifications(<Page api={api} />);
    fireEvent.click(await screen.findByRole('button', { name: /openai/ }));
    return page;
  }
  function check(label = 'Key key-1') {
    fireEvent.click(screen.getByRole('button', { name: label + ' 操作菜单' }));
    fireEvent.click(screen.getByRole('menuitem', { name: '检查账号连接' }));
  }

  const known = async () => ({
    choices: [], capabilities: [{ provider: 'openai', canImportKey: true, canAddAccount: false,
      canSetEnabled: true, accounts: [], keys: [{ keyId: 'key-1', canRemove: true, canSetEnabled: true }] }],
  });

  const writable = async () => {
    const { capabilities } = await known();
    return {
      choices: [], capabilities: [{ ...capabilities[0],
        accounts: [{ accountId: 'acct-1', canSetEnabled: false, canRemove: true }] }],
      directory: { presets: [], providers: [{ name: 'openai', provider: 'openai', subscription: true }] },
    };
  };

  it.each([
    ['Key key-1', '删除 Key', 'missing'],
    ['Key key-1', '删除 Key', 'switch'],
    ['账号登录 acct-1', '退出账号', 'missing'],
    ['账号登录 acct-1', '退出账号', 'remove'],
  ])('F16.04 %s 原可操作，重查后锁住旧开关和%s（%s）', async (label, action, reason) => {
    const next = await writable();
    const cap = next.capabilities[0];
    if (reason === 'missing') {
      cap.keys = [];
      cap.accounts = [];
    } else if (reason === 'switch') cap.keys[0].canSetEnabled = false;
    else cap.accounts[0].canRemove = false;
    const catalog = vi.fn().mockResolvedValueOnce(await writable()).mockResolvedValue(next);
    const api = fakeApi([openai], { catalog, setEnabled: vi.fn() });
    await expand(api);
    const currentRow = () => within(screen.getByRole('button', { name: label + ' 操作菜单' }).closest('li')!);
    if (label.startsWith('Key')) expect(currentRow().getByRole('switch')).toBeEnabled();
    fireEvent.click(currentRow().getByRole('button'));
    expect(screen.getByRole('menuitem', { name: action })).toBeEnabled();
    if (action === '退出账号') {
      fireEvent.click(screen.getByRole('menuitem', { name: action }));
      const confirm = await screen.findByRole('dialog', { name: action });
      fireEvent.click(within(confirm).getByRole('button', { name: '取消' }));
      expect(api.removeCredential).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole('button', { name: label + ' 操作菜单' }));
    }
    const row = currentRow();
    fireEvent.click(screen.getByRole('menuitem', { name: '检查账号连接' }));
    expect(await row.findByText('列表已失效')).toBeVisible();
    expect(row.queryByRole('switch')).toBeNull();
    fireEvent.click(row.getByRole('button'));
    expect(screen.queryByRole('menuitem', { name: action })).toBeNull();
  });

  it('F16.10 #3455 服务商失效后收起 Pi 授权，刷新成功才能再次添加 Key', async () => {
    const list = vi.fn<ProviderAccountsApi['list']>().mockResolvedValueOnce([openai])
      .mockResolvedValueOnce([]).mockResolvedValue([openai]);
    const catalog = async () => ({
      ...await known(),
      directory: { presets: [], providers: [{ name: 'openai', provider: 'openai', subscription: false }] },
    });
    const inspect = vi.fn().mockResolvedValue({
      tool: 'pi', state: 'installed', compatibility: 'supported', version: '1.0.0',
    });
    const api = fakeApi([openai], { list, catalog, tools: { inspect }, models: vi.fn().mockResolvedValue({ models: [] }) });
    await expand(api);
    const authorize = { name: '授权 Pi 使用此供应商' };
    const append = { name: '再添加一把 Key' };
    const openPi = () => fireEvent.click(screen.getByRole('button', { name: '项目 · Pi' }));
    openPi();
    expect(await screen.findByRole('button', authorize)).toBeEnabled();
    check();
    await screen.findByText('找不到此账号，请刷新列表。');
    expect(screen.queryByRole('button', authorize)).toBeNull();
    expect(screen.getByRole('button', append)).toBeDisabled();
    fireEvent.click(screen.getByRole('button', append));
    expect(screen.queryByRole('dialog', { name: '添加供应商' })).toBeNull();
    fireEvent.click(screen.getAllByRole('button', { name: '关闭' })[0]);
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    await waitFor(() => expect(list).toHaveBeenCalledTimes(3));
    fireEvent.click(await screen.findByRole('button', { name: /openai/ }));
    openPi();
    fireEvent.click(await screen.findByRole('button', authorize));
    const form = await screen.findByRole('dialog', { name: '添加供应商' });
    expect(within(form).getByLabelText('供应商 ID')).toHaveValue('openai');
    expect(within(form).getByLabelText('供应商 ID')).toHaveAttribute('readonly');
    expect(within(form).getByLabelText('API 密钥')).toHaveValue('');
    expect(api.importKey).not.toHaveBeenCalled();
  });

  it.each([true, false])('F16.04 服务商原状态 %s，重查暂停两处总开关，刷新后按新方向操作', async enabled => {
    const list = vi.fn().mockResolvedValueOnce([{ ...openai, enabled }]).mockResolvedValue([{ ...openai, enabled: !enabled }]);
    const setEnabled = vi.fn<NonNullable<ProviderAccountsApi['setEnabled']>>(async () => {
      list.mockResolvedValue([{ ...openai, enabled }]);
    });
    renderWithNotifications(<Page api={fakeApi([openai], { list, catalog: writable, setEnabled })} />);
    if (!enabled) fireEvent.click(await screen.findByRole('button', { name: /已停用（1）/ }));
    fireEvent.click(await screen.findByRole('button', { name: /openai/ }));
    const switches = () => screen.queryAllByRole('switch', { name: '切换 openai 启用状态', hidden: true });
    expect(switches()).toHaveLength(2);
    check();
    await screen.findByText(enabled ? /服务商已停用/ : /账号已启用/);
    expect(switches()).toHaveLength(0);
    expect(setEnabled).not.toHaveBeenCalled();
    fireEvent.click(screen.getAllByRole('button', { name: '关闭' })[0]);
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    if (enabled) fireEvent.click(await screen.findByRole('button', { name: /已停用（1）/ }));
    await waitFor(() => expect(switches()).toHaveLength(1));
    await act(async () => fireEvent.click(switches()[0]));
    expect(setEnabled.mock.calls[0][0]).toMatchObject({ scope: 'provider', provider: 'openai', enabled });
  });

  it.each([true, false])('F16.04 检查后旧开关失效，原状态为 %s', async enabled => {
    const key = (value: boolean) => ({ ...openai, keys: [{ keyId: 'key-1', enabled: value }] });
    const list = vi.fn<ProviderAccountsApi['list']>().mockResolvedValueOnce([key(enabled)])
      .mockResolvedValue([key(!enabled)]);
    const setEnabled = vi.fn();
    await expand(fakeApi([key(enabled)], { list, catalog: known, setEnabled }));
    check();
    await screen.findByText(enabled ? /这把 Key 已停用/ : /账号已启用/);
    const row = within(screen.getByRole('button', { name: 'Key key-1 操作菜单' }).closest('li')!);
    expect(row.getByText('列表已失效')).toBeVisible();
    expect(row.queryByRole('switch')).toBeNull();
    fireEvent.click(row.getByRole('button', { name: 'Key key-1 操作菜单' }));
    expect(screen.queryByRole('menuitem', { name: '删除 Key' })).toBeNull();
    expect(setEnabled).not.toHaveBeenCalled();
  });

  it('F16.04 列表未变且目录超时后，Key 仍显示状态未知，刷新确认后才显示已停用', async () => {
    const entry = { ...openai, keys: [{ keyId: 'key-1', enabled: false }] };
    const initial = await writable();
    const catalog = vi.fn().mockResolvedValueOnce({
      ...initial,
      capabilities: initial.capabilities.map(cap => ({
        ...cap, keys: cap.keys.map(key => ({ ...key, canSetEnabled: false })),
      })),
    }).mockRejectedValueOnce(
      new ProviderRequestError('SERVICE_UNAVAILABLE', 'catalog', 'dispatched', 'user.provider.catalog', 'gateway-timeout'),
    ).mockResolvedValue(initial);
    const api = fakeApi([entry], { catalog });
    await expand(api);
    const key = () => within(screen.getByText('key-1').closest('li')!);
    expect(key().getByText('状态未知')).toBeVisible();
    check();
    await screen.findByText(/服务商目录读取失败/);
    expect(api.list).toHaveBeenCalledTimes(2);
    expect(key().getByText('状态未知')).toBeVisible();
    expect(key().queryByText('已停用')).toBeNull();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    await waitFor(() => expect(key().getByText('已停用')).toBeVisible());
  });

  it('F16.04 目录失败时保留刚读到的订阅停用状态和具体恢复提示', async () => {
    const disabled = { ...openai, accounts: [{ accountId: 'acct-1', enabled: false }] };
    const list = vi.fn().mockResolvedValueOnce([openai]).mockResolvedValue([disabled]);
    const catalog = vi.fn().mockResolvedValueOnce(await writable()).mockRejectedValueOnce(
      new ProviderRequestError('SERVICE_UNAVAILABLE', 'catalog', 'dispatched', 'user.provider.catalog', 'gateway-timeout'),
    );
    await expand(fakeApi([openai], { list, catalog }));
    const account = () => within(screen.getByRole('button', { name: '账号登录 acct-1 操作菜单' }).closest('li')!);
    expect(account().getByText('已启用')).toBeVisible();
    check('账号登录 acct-1');
    await screen.findByText(/服务商目录读取失败/);
    expect(account().getByText('已停用')).toBeVisible();
    expect(account().queryByText('已启用')).toBeNull();
    expect(screen.getByRole('alert')).toHaveTextContent('读取 Magpie 超时');
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
  });

  it('F16.04 单行目录失败保留列表，暂停详情及全局添加，刷新恢复', async () => {
    const catalog = vi.fn().mockResolvedValueOnce(await writable())
      .mockRejectedValueOnce(failure('SERVICE_UNAVAILABLE', 'catalog')).mockResolvedValue(await writable());
    const update = vi.fn();
    const api = fakeApi([openai], { catalog, update });
    await expand(api);
    expect(screen.getByRole('button', { name: '再添加一把 Key' })).toBeEnabled();
    check();
    await screen.findByText(/服务商目录读取失败/);
    expect(screen.getByText('key-1')).toBeVisible();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByRole('button', { name: '添加供应商' })).toBeNull();
    for (const name of ['添加', '再添加一把 Key', '再登录一个账号']) {
      const control = screen.getByRole('button', { name });
      expect(control).toBeDisabled();
      fireEvent.click(control);
    }
    expect(api.importKey).not.toHaveBeenCalled();
    expect(api.beginLogin).not.toHaveBeenCalled();
    expect(update).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '再添加一把 Key' })).toBeEnabled());
    await waitFor(() => expect(screen.queryByText(/服务商目录读取失败/)).toBeNull());
  });

  it('F16.04 目录缺失时区分未确认的 Key 和明确停用的登录账号', async () => {
    const off = { ...openai, keys: [{ keyId: 'key-1', enabled: false }], accounts: [{ accountId: 'acct-1', enabled: false }] };
    await expand(fakeApi([off]));
    check();
    expect(await screen.findByText(/无法确认这把 Key/)).toBeVisible();
    check('账号登录 acct-1');
    expect(await screen.findByText(/此账号已停用/)).toBeVisible();
    expect(within(screen.getByText('key-1').closest('li')!).queryByRole('switch')).toBeNull();
  });

  it('F16.04 缺少服务商状态证据时不报告停用', async () => {
    const list = vi.fn<ProviderAccountsApi['list']>().mockResolvedValueOnce([openai])
      .mockResolvedValue([{ ...openai, enabled: false }]);
    await expand(fakeApi([openai], { list }));
    check();
    expect(await screen.findByText(/无法确认服务商状态/)).toBeVisible();
  });

  it('重新只读核对目标，另一把已启用的 Key 不能替代目标', async () => {
    const list = vi.fn<ProviderAccountsApi['list']>().mockResolvedValueOnce([two])
      .mockResolvedValueOnce([{ ...two, keys: [{ keyId: 'key-1', enabled: false }, two.keys[1]] }])
      .mockResolvedValueOnce([{ ...two, keys: [two.keys[1]] }]).mockResolvedValue([two]);
    const api = fakeApi([two], { list, catalog: known });
    await expand(api);
    check();
    expect(await screen.findByText(/这把 Key 已停用/)).toBeInTheDocument();
    check();
    expect(await screen.findByText(/找不到此账号/)).toBeInTheDocument();
    expect(within(screen.getByText('key-1').closest('li')!).queryByRole('switch')).toBeNull();
    check('Key key-2');
    expect(await screen.findByText(/尚未核实此账号/)).toBeInTheDocument();
    expect(screen.queryByText(/找不到此账号|连接成功/)).toBeNull();
    expect(list).toHaveBeenCalledTimes(4);
    for (const args of list.mock.calls.slice(1)) expect(args).toEqual([expect.any(AbortSignal)]);
    expect(api.importKey).not.toHaveBeenCalled();
  });

  it('切换检查对象即取消旧读取，只呈现最新结果，网关失败可重试', async () => {
    let finish!: (value: ProviderEntry[]) => void;
    const list = vi.fn<ProviderAccountsApi['list']>().mockResolvedValueOnce([two])
      .mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
      .mockRejectedValueOnce(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'unknown', 'user.provider.list', 'gateway-offline'))
      .mockResolvedValue([two]);
    await expand(fakeApi([two], { list }));
    check();
    check('账号登录 acct-1');
    expect(list.mock.calls[1][0]?.aborted).toBe(true);
    expect(await screen.findByText(/网关未运行/)).toBeInTheDocument();
    finish([]);
    check('账号登录 acct-1');
    expect(await screen.findByText(/尚未核实此账号/)).toBeInTheDocument();
    expect(screen.queryByText(/找不到此账号|网关未运行/)).toBeNull();
  });

  it('F16.04 重复编号时不推断状态，检查失败不回显敏感内容', async () => {
    const list = vi.fn<ProviderAccountsApi['list']>().mockResolvedValueOnce([two])
      .mockResolvedValueOnce([{ ...two, keys: [...two.keys, two.keys[0]] }])
      .mockRejectedValueOnce(new Error('https://unexpected.invalid/secret'));
    await expand(fakeApi([two], { list }));
    check();
    expect(await screen.findByText(/无法唯一识别此账号/)).toBeInTheDocument();
    check();
    expect(await screen.findByText(/未能读取账号/)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent('unexpected.invalid');
  });

  it('F16.04 服务商目录无启用模型，重查同一 Key 时仍不推断授权', async () => {
    const catalog = (on: boolean) => ({
      capabilities: [], choices: [], directory: { presets: [], providers: [
        { provider: 'openai', name: 'openai', subscription: false, models: [{ id: 'one', name: 'One', on }] },
      ] },
    });
    const read = vi.fn<NonNullable<ProviderAccountsApi['catalog']>>()
      .mockResolvedValueOnce(catalog(true)).mockResolvedValueOnce(catalog(false)).mockResolvedValue(catalog(true));
    await expand(fakeApi([two], { catalog: read }));
    check();
    expect(await screen.findByText(/服务商目录中没有启用的模型/)).toBeInTheDocument();
    check();
    expect(await screen.findByText(/尚未核实此账号/)).toBeInTheDocument();
    expect(screen.queryByText(/没有启用的模型|连接成功/)).toBeNull();
    expect(read).toHaveBeenCalledTimes(3);
  });

  it('F16.04 网关无权切换且未返回确定状态时不误报停用', async () => {
    const catalog = async () => ({
      choices: [], capabilities: [{ provider: 'openai', canImportKey: true, canAddAccount: false,
        canSetEnabled: true, accounts: [], keys: [{ keyId: 'key-1', canRemove: true, canSetEnabled: false }] }],
    });
    await expand(fakeApi([{ ...two, keys: [{ keyId: 'key-1', enabled: false }] }], { catalog }));
    check();
    expect(await screen.findByText(/无法确认这把 Key 的状态/)).toBeInTheDocument();
    expect(screen.queryByText(/这把 Key 已停用/)).toBeNull();
  });
});
