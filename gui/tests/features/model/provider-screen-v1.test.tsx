/**
 * Decision record (ppx-v1, 2026-12-12; docs/design/provider-proxy-magpie-2026-12-12.md §4):
 * - Fail-first behavioral tests for the V1 shared provider screen built over the existing six methods.
 * - Covers search, state filtering, disabled fold, separate account/key groups, safe masking of identifying
 *   labels, parent-disabled vs individually-off status, accessible switches and catalog actions routing to
 *   useNotifyUnavailable with zero extra requests, labeled action menus, Add choice UI handing off to the
 *   existing AddProviderDialog via actions.onOpenAdd, missing write actions on the admitted page, and stale
 *   read retention on refresh failure while clearing on forbidden.
 */
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import {
  ProviderKeysView,
  ProviderRequestError,
  useProviderKeysController,
  type ProviderAccountsApi,
  type ProviderEntry,
} from '../../../src/features/model';
import { maskCredentialLabel } from '../../../src/features/model/impl/views/provider-screen/provider-mask';
import { expectUnavailableToast, renderWithNotifications } from '../../support/notify-harness';

function Page({ api }: { readonly api: ProviderAccountsApi }) {
  const { model, actions } = useProviderKeysController(api);
  return <ProviderKeysView model={model} actions={actions} />;
}

const activeAlpha: ProviderEntry = {
  provider: 'alpha-provider',
  enabled: true,
  accounts: [
    { accountId: 'alice.smith@example.invalid', enabled: true },
    { accountId: 'acct-2', enabled: false },
  ],
  keys: [
    { keyId: 'sk-live-998877665544332211', enabled: true },
    { keyId: 'key-safe-2', enabled: false },
  ],
};

const disabledBeta: ProviderEntry = {
  provider: 'beta-provider',
  enabled: false,
  accounts: [{ accountId: '{"token":"raw-payload-secret"}', enabled: true }],
  keys: [{ keyId: 'key-beta-1', enabled: true }],
};

function dismissToasts() {
  for (const button of screen.queryAllByRole('button', { name: '关闭提示' })) {
    fireEvent.click(button);
  }
}

function makeApi(entries: ProviderEntry[] = [activeAlpha, disabledBeta], overrides: Partial<ProviderAccountsApi> = {}) {
  return {
    list: vi.fn(async () => entries),
    importKey: vi.fn(async () => undefined),
    beginLogin: vi.fn(async () => ({
      operationId: 'op-1',
      state: 'waiting' as const,
      userCode: 'AB-CD',
      verificationUrl: 'https://example.invalid/device',
    })),
    loginStatus: vi.fn(async () => ({
      operationId: 'op-1',
      state: 'waiting' as const,
      userCode: 'AB-CD',
      verificationUrl: 'https://example.invalid/device',
    })),
    submitCallback: vi.fn(async () => ({
      operationId: 'op-1',
      state: 'done' as const,
      userCode: null,
      verificationUrl: null,
    })),
    cancelLogin: vi.fn(async () => undefined),
    removeCredential: vi.fn(async () => undefined),
    ...overrides,
  } satisfies ProviderAccountsApi;
}

describe('V1 provider directory search, filter and disabled fold', () => {
  it('folds disabled providers under a counted heading until expanded', async () => {
    renderWithNotifications(<Page api={makeApi()} />);
    expect(await screen.findByRole('button', { name: /alpha-provider/ })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /beta-provider/ })).toBeNull();
    const fold = screen.getByRole('button', { name: /已停用（1）/ });
    expect(fold).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(fold);
    expect(fold).toHaveAttribute('aria-expanded', 'true');
    const betaRow = screen.getByRole('button', { name: /beta-provider/ });
    expect(betaRow).toHaveTextContent('已停用');
  });

  it('searches configured providers, filters by state and shows no-match recovery without synthetic rows', async () => {
    renderWithNotifications(<Page api={makeApi()} />);
    await screen.findByRole('button', { name: /alpha-provider/ });

    const search = screen.getByRole('searchbox', { name: '搜索已配置的服务商' });
    fireEvent.change(search, { target: { value: 'beta' } });
    expect(screen.queryByRole('button', { name: /alpha-provider/ })).toBeNull();
    expect(screen.getByRole('button', { name: /beta-provider/ })).toBeInTheDocument();

    fireEvent.change(search, { target: { value: 'no-such-vendor' } });
    expect(screen.getByText('没有匹配的服务商')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '清除筛选' }));
    expect(screen.getByRole('button', { name: /alpha-provider/ })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '已停用' }));
    expect(screen.queryByRole('button', { name: /alpha-provider/ })).toBeNull();
    expect(screen.getByRole('button', { name: /beta-provider/ })).toBeInTheDocument();
  });
});

describe('V1 expanded provider groups, masking, switches and action menu', () => {
  it('separates accounts and API keys, masks identifying labels and distinguishes parent-disabled state', async () => {
    renderWithNotifications(<Page api={makeApi()} />);
    fireEvent.click(await screen.findByRole('button', { name: /alpha-provider/ }));

    const accountsGroup = screen.getByRole('region', { name: /订阅账号/ });
    const keysGroup = screen.getByRole('region', { name: /API Key/ });
    expect(within(accountsGroup).getByText('al***@example.invalid')).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('alice.smith@example.invalid');
    expect(within(accountsGroup).getByText('acct-2')).toBeInTheDocument();
    expect(within(keysGroup).getByText('key-safe-2')).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('sk-live-998877665544332211');

    fireEvent.click(within(keysGroup).getByRole('button', { name: '再添加一把 Key' }));
    const dialog = await screen.findByRole('dialog', { name: '添加 provider' });
    const nameInput = within(dialog).getByLabelText('Provider 名');
    expect(nameInput).toHaveValue('alpha-provider');
    expect(nameInput).toHaveAttribute('readonly');
    expect(within(dialog).queryByRole('checkbox')).toBeNull();
    expect(within(dialog).getByText(/原有 Key 会保留/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));

    fireEvent.click(screen.getByRole('button', { name: /已停用（1）/ }));
    fireEvent.click(screen.getByRole('button', { name: /beta-provider/ }));
    expect(document.body.textContent).not.toContain('raw-payload-secret');
    expect(screen.getAllByText('随服务商停用').length).toBeGreaterThanOrEqual(2);
  });

  it('reuses the clicked row safe presentation in RemoveCredentialDialog while submitting the raw target ID to daemon', async () => {
    const withIndexedPayloads: ProviderEntry = {
      provider: 'alpha-provider',
      enabled: true,
      accounts: [
        { accountId: 'alice.smith@example.invalid', enabled: true },
        { accountId: '{"token":"second-raw-payload"}', enabled: true },
      ],
      keys: [{ keyId: 'sk-live-998877665544332211', enabled: true }],
    };
    const api = makeApi([withIndexedPayloads]);
    renderWithNotifications(<Page api={api} />);
    fireEvent.click(await screen.findByRole('button', { name: /alpha-provider/ }));

    fireEvent.click(screen.getByRole('button', { name: '订阅账号 al***@example.invalid 操作菜单' }));
    fireEvent.click(within(screen.getByRole('menu', { name: '订阅账号 al***@example.invalid 操作菜单' })).getByRole('menuitem', { name: '退出账号' }));
    const emailDialog = await screen.findByRole('dialog', { name: '退出账号' });
    expect(within(emailDialog).getByText('al***@example.invalid')).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('alice.smith@example.invalid');
    fireEvent.click(within(emailDialog).getByRole('button', { name: '退出账号' }));
    await waitFor(() => expect(api.removeCredential).toHaveBeenCalledWith('alpha-provider', {
      kind: 'account',
      id: 'alice.smith@example.invalid',
    }));

    fireEvent.click(screen.getByRole('button', { name: '订阅账号 订阅账号 #2 操作菜单' }));
    fireEvent.click(within(screen.getByRole('menu', { name: '订阅账号 订阅账号 #2 操作菜单' })).getByRole('menuitem', { name: '退出账号' }));
    const payloadDialog = await screen.findByRole('dialog', { name: '退出账号' });
    expect(within(payloadDialog).getByText('订阅账号 #2')).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('second-raw-payload');
    fireEvent.click(within(payloadDialog).getByRole('button', { name: '退出账号' }));
    await waitFor(() => expect(api.removeCredential).toHaveBeenCalledWith('alpha-provider', {
      kind: 'account',
      id: '{"token":"second-raw-payload"}',
    }));
  });

  it('keeps provider and credential switches outside disclosure, preserves state and notifies unavailable without extra requests', async () => {
    const api = makeApi();
    renderWithNotifications(<Page api={api} />);
    await screen.findByRole('button', { name: /alpha-provider/ });

    const providerSwitch = screen.getByRole('switch', { name: '切换 alpha-provider 启用状态' });
    expect(providerSwitch).toHaveAttribute('aria-checked', 'true');
    expect(providerSwitch.closest('button.disclosure-trigger')).toBeNull();
    fireEvent.click(providerSwitch);
    expectUnavailableToast('切换 alpha-provider 状态暂不可用。');
    expect(providerSwitch).toHaveAttribute('aria-checked', 'true');
    expect(api.list).toHaveBeenCalledTimes(1);
    expect(api.importKey).not.toHaveBeenCalled();
    expect(api.removeCredential).not.toHaveBeenCalled();
    dismissToasts();

    fireEvent.click(screen.getByRole('button', { name: /alpha-provider/ }));
    const keySwitch = screen.getByRole('switch', { name: /切换 alpha-provider Key key-safe-2 启用状态/ });
    expect(keySwitch).toHaveAttribute('aria-checked', 'false');
    fireEvent.click(keySwitch);
    expectUnavailableToast('切换 Key 状态暂不可用。');
    expect(keySwitch).toHaveAttribute('aria-checked', 'false');
  });

  it('puts dangerous removal behind a labeled menu with confirmation, closes on Escape with focus return and notifies unavailable on missing capabilities', async () => {
    const api = makeApi();
    renderWithNotifications(<Page api={api} />);
    fireEvent.click(await screen.findByRole('button', { name: /alpha-provider/ }));

    const menuTrigger = screen.getByRole('button', { name: 'Key key-safe-2 操作菜单' });
    fireEvent.click(menuTrigger);
    expect(menuTrigger).toHaveAttribute('aria-expanded', 'true');
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(menuTrigger).toHaveAttribute('aria-expanded', 'false');
    expect(document.activeElement).toBe(menuTrigger);

    fireEvent.click(menuTrigger);
    const menu = screen.getByRole('menu', { name: 'Key key-safe-2 操作菜单' });
    fireEvent.click(within(menu).getByRole('menuitem', { name: '查看配额与用量' }));
    expectUnavailableToast('查看配额与用量暂不可用。');
    dismissToasts();

    fireEvent.click(menuTrigger);
    fireEvent.click(within(screen.getByRole('menu', { name: 'Key key-safe-2 操作菜单' })).getByRole('menuitem', { name: '删除 Key' }));
    const confirm = await screen.findByRole('dialog', { name: '删除 Key' });
    expect(confirm).toHaveTextContent('使用 alpha-provider 的 Agent 会改用其余 2 个已启用的账号或 Key。');
    fireEvent.click(within(confirm).getByRole('button', { name: '删除 Key' }));
    await waitFor(() => expect(api.removeCredential).toHaveBeenCalledWith('alpha-provider', { kind: 'key', id: 'key-safe-2' }));
    await waitFor(() => expect(api.list).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole('dialog', { name: '删除 Key' })).toBeNull();
  });
});

describe('V1 add choice UI, missing ports and stale reads', () => {
  it('offers searchable choice sheet with catalog unavailable notice, hands off to AddProviderDialog and preserves query', async () => {
    const api = makeApi();
    renderWithNotifications(<Page api={api} />);
    await screen.findByRole('button', { name: /alpha-provider/ });

    fireEvent.click(screen.getByRole('button', { name: '选择服务商' }));
    const choiceDialog = await screen.findByRole('dialog', { name: '选择模型服务商' });
    const search = within(choiceDialog).getByRole('searchbox', { name: '搜索服务商' });
    fireEvent.change(search, { target: { value: 'custom-gw' } });

    fireEvent.click(within(choiceDialog).getByRole('button', { name: '读取预设目录' }));
    expectUnavailableToast('读取预设服务商目录暂不可用。');

    const keySection = within(choiceDialog).getByRole('region', { name: 'API Key' });
    fireEvent.click(within(keySection).getByRole('button', { name: /手动输入服务商名/ }));
    const addDialog = await screen.findByRole('dialog', { name: '添加 provider' });
    expect(within(addDialog).getByLabelText('Provider 名')).toHaveValue('custom-gw');
    expect(within(addDialog).getByRole('tab', { name: 'API Key' })).toHaveAttribute('aria-selected', 'true');

    fireEvent.click(within(addDialog).getByRole('button', { name: '取消' }));
    fireEvent.click(screen.getByRole('button', { name: '选择服务商' }));
    const reopened = await screen.findByRole('dialog', { name: '选择模型服务商' });
    expect(within(reopened).getByRole('searchbox', { name: '搜索服务商' })).toHaveValue('custom-gw');
  });

  it('keeps add-choice actions reachable with unavailable notices on an admitted read-only page without collecting secrets', async () => {
    const { importKey: _i, beginLogin: _b, removeCredential: _r, ...readOnly } = makeApi([activeAlpha]);
    renderWithNotifications(<Page api={readOnly} />);
    await screen.findByRole('button', { name: /alpha-provider/ });

    fireEvent.click(screen.getByRole('button', { name: '选择服务商' }));
    const choice = await screen.findByRole('dialog', { name: '选择模型服务商' });

    fireEvent.click(within(choice).getByRole('button', { name: '读取预设目录' }));
    expectUnavailableToast('读取预设服务商目录暂不可用。');
    dismissToasts();

    const subSection = within(choice).getByRole('region', { name: '订阅账号' });
    fireEvent.click(within(subSection).getByRole('button', { name: /手动输入服务商名/ }));
    expectUnavailableToast('订阅账号登录暂不可用。');
    expect(screen.queryByRole('dialog', { name: '添加 provider' })).toBeNull();
    dismissToasts();

    const keySection = within(choice).getByRole('region', { name: 'API Key' });
    fireEvent.click(within(keySection).getByRole('button', { name: /手动输入服务商名/ }));
    expectUnavailableToast('添加 Key暂不可用。');
    expect(screen.queryByRole('dialog', { name: '添加 provider' })).toBeNull();
    expect(screen.queryByLabelText('Key')).toBeNull();
    expect(readOnly.list).toHaveBeenCalledTimes(1);
  });

  it('keeps missing write actions reachable with unavailable notices without collecting secrets or bypassing remove restriction', async () => {
    const { importKey: _i, beginLogin: _b, removeCredential: _r, ...readOnly } = makeApi([activeAlpha]);
    renderWithNotifications(<Page api={readOnly} />);
    await screen.findByRole('button', { name: /alpha-provider/ });

    fireEvent.click(screen.getByRole('button', { name: '添加' }));
    expectUnavailableToast('添加模型服务商暂不可用。');
    expect(screen.queryByRole('dialog')).toBeNull();
    dismissToasts();

    fireEvent.click(screen.getByRole('button', { name: /alpha-provider/ }));
    fireEvent.click(screen.getByRole('button', { name: '再登录一个账号' }));
    expectUnavailableToast('订阅账号登录暂不可用。');
    dismissToasts();
    fireEvent.click(screen.getByRole('button', { name: '再添加一把 Key' }));
    expectUnavailableToast('添加 Key暂不可用。');
    expect(screen.queryByRole('dialog')).toBeNull();
    dismissToasts();

    fireEvent.click(screen.getByRole('button', { name: 'Key key-safe-2 操作菜单' }));
    fireEvent.click(within(screen.getByRole('menu', { name: 'Key key-safe-2 操作菜单' })).getByRole('menuitem', { name: '删除 Key' }));
    expectUnavailableToast('删除账号或 Key暂不可用。');
    expect(screen.queryByRole('dialog', { name: '删除 Key' })).toBeNull();
  });

  it('keeps the last successful list visibly stale with all writes disabled (including choice sheet, row add and remove) after a refresh failure and clears it when forbidden', async () => {
    const list = vi.fn<ProviderAccountsApi['list']>()
      .mockResolvedValueOnce([activeAlpha])
      .mockRejectedValueOnce(new ProviderRequestError('DAEMON_ERROR', 'list', 'dispatched'))
      .mockRejectedValueOnce(new ProviderRequestError('CALLER_NOT_AUTHORIZED', 'list', 'dispatched'));
    renderWithNotifications(<Page api={makeApi([activeAlpha], { list })} />);
    expect(await screen.findByRole('button', { name: /alpha-provider/ })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    expect(await screen.findByText(/当前显示上次读取结果/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /alpha-provider/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '选择服务商' })).toBeDisabled();
    expect(screen.getByRole('switch', { name: '切换 alpha-provider 启用状态' })).toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: /alpha-provider/ }));
    expect(screen.getByRole('button', { name: '再登录一个账号' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '再添加一把 Key' })).toBeDisabled();
    expect(screen.getByRole('switch', { name: '切换 alpha-provider Key key-safe-2 启用状态' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Key key-safe-2 操作菜单' }));
    expect(within(screen.getByRole('menu', { name: 'Key key-safe-2 操作菜单' })).queryByRole('menuitem', { name: '删除 Key' })).toBeNull();

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '重新读取' }));
    });
    expect(await screen.findByText('没有管理 provider 的权限')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /alpha-provider/ })).toBeNull();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '选择服务商' })).toBeDisabled();
  });

  it('masks emails, phone numbers, raw keys, JWTs, URLs and payloads while preserving safe opaque IDs', () => {
    expect(maskCredentialLabel('alice.smith@example.invalid', 'account', 0)).toEqual({
      label: 'al***@example.invalid',
      masked: true,
    });
    expect(maskCredentialLabel('+8613800138000', 'account', 0)).toEqual({
      label: '861***00',
      masked: true,
    });
    expect(maskCredentialLabel('sk-live-1234567890abcdef', 'key', 0)).toEqual({
      label: 'sk-…cdef',
      masked: true,
    });
    expect(maskCredentialLabel('eyJhbGciOiJIUzI1NiJ9.payload', 'account', 1)).toEqual({
      label: 'eyJ…load',
      masked: true,
    });
    expect(maskCredentialLabel('https://secret.invalid/callback?code=1', 'account', 2)).toEqual({
      label: '订阅账号 #3',
      masked: true,
    });
    expect(maskCredentialLabel('   ', 'key', 1)).toEqual({
      label: 'Key #2',
      masked: true,
    });
    expect(maskCredentialLabel('sample-key-id', 'key', 0)).toEqual({
      label: 'sample-key-id',
      masked: false,
    });
  });

  it('renders long provider names and controls cleanly across light and dark theme roots', async () => {
    const longProvider: ProviderEntry = {
      provider: 'very-long-provider-name-without-spaces-for-390px-wrapping-check-0123456789',
      enabled: true,
      accounts: [{ accountId: 'acct-1', enabled: true }],
      keys: [{ keyId: 'key-1', enabled: true }],
    };
    for (const theme of ['light', 'dark'] as const) {
      document.documentElement.setAttribute('data-theme', theme);
      const { unmount } = renderWithNotifications(<Page api={makeApi([longProvider])} />);
      const disclosure = await screen.findByRole('button', { name: new RegExp(longProvider.provider) });
      expect(disclosure).toBeInTheDocument();
      fireEvent.click(disclosure);
      expect(screen.getByRole('region', { name: /订阅账号/ })).toBeInTheDocument();
      expect(screen.getByRole('region', { name: /API Key/ })).toBeInTheDocument();
      unmount();
    }
    document.documentElement.removeAttribute('data-theme');
  });
});
