/**
 * Decision record (ppx-p4 model slice, 2026-12-12):
 * - Focused controller tests for catalog reads alongside list reads, generation fencing, fail-closed null
 *   catalog handling, legacy undefined-catalog fallback, exact capability-boolean gating, duplicate-click guard
 *   through read-back + refresh, unconfirmed/disappeared post-write state handling, distinct failures and
 *   secret hygiene on disallowed manual submission.
 * - Pulls the baseline catalog and list rows from `contractExamples`; modified copies are used only for
 *   negative-control capability overrides.
 */
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { UserProviderCatalogResult, UserProviderSetEnabledParams } from '../../../src/client/generated/types';
import { connectContractMock, contractExamples } from '../../../src/dev/contract-mock/index.ts';
import {
  createProviderAccountsApi,
  LocalModelAccounts,
  ProviderRequestError,
  useProviderKeysController,
  type ProviderAccountsApi,
  type ProviderEntry,
  type ProviderKeysActions,
  type ProviderKeysViewModel,
} from '../../../src/features/model';
import { expectUnavailableToast, renderWithNotifications } from '../../support/notify-harness';

interface ControllerState {
  readonly model: ProviderKeysViewModel;
  readonly actions: ProviderKeysActions;
}

const DECLARED_CATALOG = contractExamples('user.provider.catalog')
  .find((item) => item.kind === 'success')!.result as unknown as UserProviderCatalogResult;

const DECLARED_PROVIDERS = (
  contractExamples('user.provider.list').find((item) => item.kind === 'success')!.result as {
    readonly providers: readonly ProviderEntry[];
  }
).providers;

const EXAMPLE_ENTRY: ProviderEntry = DECLARED_PROVIDERS[0]!;
const MANAGED_ENTRY: ProviderEntry = {
  provider: 'example-managed',
  enabled: true,
  accounts: [],
  keys: [{ keyId: 'managed-key-id', enabled: true }],
};

function makeApi(overrides: Partial<ProviderAccountsApi> = {}): ProviderAccountsApi {
  return {
    list: vi.fn(async () => [EXAMPLE_ENTRY, MANAGED_ENTRY]),
    catalog: vi.fn(async () => DECLARED_CATALOG),
    importKey: vi.fn(async () => undefined),
    beginLogin: vi.fn(async () => ({ operationId: 'op-1', state: 'waiting' as const, userCode: 'AB-CD', verificationUrl: 'https://example.invalid/device' })),
    loginStatus: vi.fn(async () => ({ operationId: 'op-1', state: 'waiting' as const, userCode: 'AB-CD', verificationUrl: 'https://example.invalid/device' })),
    submitCallback: vi.fn(async () => ({ operationId: 'op-1', state: 'done' as const, userCode: null, verificationUrl: null })),
    cancelLogin: vi.fn(async () => undefined),
    removeCredential: vi.fn(async () => undefined),
    setEnabled: vi.fn(async () => undefined),
    ...overrides,
  };
}

function mountController(initialApi: ProviderAccountsApi) {
  let latest!: ControllerState;
  let swapApi!: (next: ProviderAccountsApi) => void;
  function Probe() {
    const [api, setApi] = useState(initialApi);
    swapApi = setApi;
    latest = useProviderKeysController(api);
    return null;
  }
  renderWithNotifications(<Probe />);
  return {
    get: () => latest,
    swap: (next: ProviderAccountsApi) => act(() => { swapApi(next); }),
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

async function reviewedDisable() {
  await screen.findByText('会失去所选模型');
  const confirm = screen.getByRole('button', { name: '确认停用' });
  expect(confirm).toBeEnabled();
  return confirm;
}

function dismissToasts() {
  for (const close of screen.queryAllByRole('button', { name: '关闭提示' })) fireEvent.click(close);
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('catalog reads, fail-closed null state, legacy fallback and generation fencing', () => {
  it('does not restart a manual recovery while its read is pending', async () => {
    const read = deferred<readonly ProviderEntry[]>();
    const list = vi.fn<ProviderAccountsApi['list']>()
      .mockRejectedValueOnce(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'dispatched', 'user.provider.list', 'gateway-offline'))
      .mockReturnValue(read.promise);
    const inspect = vi.fn().mockResolvedValue({ tool: 'magpie', state: 'installed', service: 'unregistered' });
    const { get } = mountController(makeApi({ list, tools: { inspect } }));
    await waitFor(() => expect(get().model.recovery?.title).toBe('Magpie 服务未注册'));
    act(() => {
      get().actions.onRefresh();
      get().actions.onRefresh();
    });
    expect(list).toHaveBeenCalledTimes(2);
    await act(async () => read.resolve([]));
    expect(get().model.recovery).toBeUndefined();
  });

  it('drops a late Magpie diagnostic when the connection changes', async () => {
    const probe = deferred<Awaited<ReturnType<NonNullable<ProviderAccountsApi['tools']>['inspect']>>>();
    const inspect = vi.fn(() => probe.promise);
    const old = makeApi({
      list: vi.fn().mockRejectedValue(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'dispatched', 'user.provider.list', 'service-unavailable')),
      tools: { inspect },
    });
    const { get, swap } = mountController(old);
    await waitFor(() => expect(inspect).toHaveBeenCalledTimes(1));
    swap(makeApi());
    await waitFor(() => expect(get().model.gateway).toBe('running'));
    await act(async () => probe.resolve({
      tool: 'magpie', state: 'installed', service: 'unregistered', compatibility: 'unknown', version: '0.1.6569',
      automatic: false, platform: 'Darwin/arm64',
    }));
    expect(get().model.gateway).toBe('running');
    expect(get().model.recovery).toBeUndefined();
    expect(get().model.catalog).toEqual(DECLARED_CATALOG);
  });

  it('refuses stale editing, sends a confirmed removal once, and latches an uncertain outcome', async () => {
    const catalog = contractExamples('user.provider.catalog').find((item) => item.name === 'directory')!.result as unknown as UserProviderCatalogResult;
    const pending = deferred<void>();
    const update = vi.fn(() => pending.promise);
    const api = makeApi({ catalog: async () => catalog, update });
    const { get } = mountController(api);
    await waitFor(() => expect(get().model.catalog).toEqual(catalog));
    const target = {
      action: 'remove' as const, provider: 'example', confirm: true as const,
      expectedRevision: catalog.directory!.providers[0].revision,
    };
    act(() => {
      get().actions.onUpdate?.({ ...target, expectedRevision: 'old' });
      get().actions.onUpdate?.({ ...target, confirm: undefined });
      get().actions.onUpdate?.({ ...target, provider: 'example-managed' });
    });
    expect(update).not.toHaveBeenCalled();
    act(() => {
      get().actions.onUpdate?.(target);
      get().actions.onUpdate?.(target);
    });
    expect(update).toHaveBeenCalledTimes(1);
    await act(async () => pending.reject(new ProviderRequestError('SUBMIT_OUTCOME_UNKNOWN', 'update', 'unknown')));
    expect(get().model.outcomeUnknown).toBe(true);
    act(() => { get().actions.onUpdate?.(target); });
    expect(update).toHaveBeenCalledTimes(1);
  });

  it('says that this Magpie cannot take an edit and neither repeats it nor reports success', async () => {
    const catalog = contractExamples('user.provider.catalog').find((item) => item.name === 'directory')!.result as unknown as UserProviderCatalogResult;
    const update = vi.fn().mockRejectedValue(new ProviderRequestError('UNSUPPORTED_CAPABILITY', 'update', 'dispatched', 'user.provider.update'));
    const { get } = mountController(makeApi({ catalog: async () => catalog, update }));
    await waitFor(() => expect(get().model.catalog).toEqual(catalog));
    await act(async () => {
      get().actions.onUpdate?.({
        action: 'remove', provider: 'example', confirm: true, expectedRevision: catalog.directory!.providers[0].revision,
      });
    });
    expect(await screen.findByText('这个版本的 Magpie 做不了这项修改。请更新 Magpie，或在 Magpie 里修改。')).toBeInTheDocument();
    expect(screen.queryByText('已移除供应商。')).toBeNull();
    expect(get().model.outcomeUnknown).toBe(false);
    expect(update).toHaveBeenCalledTimes(1);
  });

  it.each(['stale settings', 'unreadable directory', 'matching settings', 'matching settings without a model list'] as const)(
    'checks %s before reporting that model settings were saved', async (result) => {
      const catalog = contractExamples('user.provider.catalog').find((item) => item.name === 'directory')!.result as unknown as UserProviderCatalogResult;
      const row = catalog.directory!.providers[0];
      const settings = { mode: 'selected' as const, models: ['demo'], fallback: [], unlisted: false };
      const postSaveCatalog = deferred<UserProviderCatalogResult>();
      const update = vi.fn(async () => undefined);
      const api = makeApi({
        catalog: vi.fn().mockResolvedValueOnce(catalog).mockReturnValueOnce(postSaveCatalog.promise),
        update,
      });
      const { get } = mountController(api);
      await waitFor(() => expect(get().model.catalog).toEqual(catalog));
      expect(row.fallback).not.toEqual(settings.fallback);
      act(() => {
        get().actions.onUpdate?.({ action: 'save', provider: row.provider, expectedRevision: row.revision, settings });
      });
      await waitFor(() => expect(api.catalog).toHaveBeenCalledTimes(2));
      expect(update).toHaveBeenCalledTimes(1);
      expect(screen.queryByText('已保存模型设置。')).toBeNull();
      await act(async () => {
        if (result === 'unreadable directory') {
          postSaveCatalog.reject(new ProviderRequestError('SERVICE_UNAVAILABLE', 'catalog', 'dispatched'));
        } else {
          const models = result === 'matching settings without a model list' ? undefined : row.models;
          postSaveCatalog.resolve(result === 'stale settings' ? catalog : {
            ...catalog, directory: {
              ...catalog.directory!, providers: [{ ...row, models, fallback: [], revision: 'after-save' }],
            },
          });
        }
      });
      await waitFor(() => expect(get().model.switchBusy).toBe(false));
      if (result === 'matching settings' || result === 'matching settings without a model list') {
        expect(screen.getByText('已保存模型设置。')).toBeVisible();
      } else {
        expect(screen.queryByText('已保存模型设置。')).toBeNull();
        expect(screen.getByText(/请先刷新列表核对/)).toBeVisible();
        expect(update).toHaveBeenCalledTimes(1);
      }
    },
  );

  it('loads catalog from Contract Mock alongside list and handles stateless toggle without false success', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success', cases: { 'user.provider.catalog': 'accepted' } });
    const api = createProviderAccountsApi({
      client: bootstrap.connection.client,
      methodAccess: bootstrap.connection.methodAccess,
    })!;
    const { get } = mountController(api);
    await waitFor(() => expect(get().model.catalog).toEqual(DECLARED_CATALOG));
    expect(get().actions.onSetEnabled).toBeTypeOf('function');

    act(() => {
      get().actions.onSetEnabled?.({ provider: 'example', scope: 'provider', enabled: false });
    });
    await waitFor(() => expect(get().model.switchBusy).toBe(false));
    expect(screen.queryByText('已停用。')).toBeNull();
    expect(screen.getByText(/状态未确认/)).toBeInTheDocument();
  });

  it('keeps catalog undefined on legacy clients while retaining manual add/login/removal and no switch', async () => {
    const { catalog: _c, setEnabled: _s, ...legacy } = makeApi();
    const { get } = mountController(legacy);
    await waitFor(() => expect(get().model.gateway).toBe('running'));
    expect(get().model.catalog).toBeUndefined();
    expect(get().actions.onSetEnabled).toBeUndefined();

    act(() => {
      get().actions.onOpenAdd?.({ provider: 'example', method: 'api-key', keepExisting: true });
    });
    expect(get().model.dialog?.kind).toBe('add');
    act(() => {
      get().actions.onSubmitKey?.(() => 'sk-legacy-1234');
    });
    await waitFor(() => expect(legacy.importKey).toHaveBeenCalledWith({
      provider: 'example',
      secret: 'sk-legacy-1234',
      createOnly: false,
    }));
  });

  it('fails closed on all mutations when catalog is null (pending/failed) while preserving working list and refresh', async () => {
    const catalogGate = deferred<UserProviderCatalogResult>();
    const api = makeApi({
      catalog: vi.fn()
        .mockReturnValueOnce(catalogGate.promise)
        .mockRejectedValueOnce(new ProviderRequestError('SERVICE_UNAVAILABLE', 'catalog', 'dispatched', 'user.provider.catalog'))
        .mockResolvedValueOnce(DECLARED_CATALOG),
    });
    const { get } = mountController(api);
    expect(get().model.catalog).toBeNull();

    await act(async () => { catalogGate.resolve(DECLARED_CATALOG); });
    await waitFor(() => expect(get().model.catalog).toEqual(DECLARED_CATALOG));

    act(() => { get().actions.onRefresh(); });
    await waitFor(() => expect(get().model.catalog).toBeNull());
    expect(get().model.gateway).toBe('running');
    expect(get().model.providers.map((p) => p.provider)).toEqual(['example', 'example-managed']);

    act(() => { get().actions.onOpenAdd?.(); });
    expect(get().model.dialog).toBeNull();
    expectUnavailableToast('添加 Key暂不可用。');
    dismissToasts();

    act(() => { get().actions.onAskRemove?.('example', { kind: 'key', id: 'sample-key-id' }); });
    expect(get().model.dialog).toBeNull();
    expectUnavailableToast('删除账号或 Key暂不可用。');
    dismissToasts();

    act(() => { get().actions.onSetEnabled?.({ provider: 'example', scope: 'provider', enabled: false }); });
    expectUnavailableToast('切换 example 状态暂不可用。');
    expect(api.importKey).not.toHaveBeenCalled();
    expect(api.beginLogin).not.toHaveBeenCalled();
    expect(api.removeCredential).not.toHaveBeenCalled();
    expect(api.setEnabled).not.toHaveBeenCalled();

    act(() => { get().actions.onRefresh(); });
    await waitFor(() => expect(get().model.catalog).toEqual(DECLARED_CATALOG));
  });

  it.each([false, true])('F16.04 fences failed row catalog reads across refresh (late=%s)', async late => {
    const directory = contractExamples('user.provider.catalog').find(item => item.name === 'directory')!.result as unknown as UserProviderCatalogResult;
    const row = directory.directory!.providers[0];
    const pending = deferred<UserProviderCatalogResult>();
    const catalog = vi.fn().mockResolvedValueOnce(directory).mockReturnValueOnce(pending.promise).mockResolvedValue(directory);
    const update = vi.fn();
    const list = vi.fn().mockResolvedValueOnce([EXAMPLE_ENTRY])
      .mockResolvedValueOnce([{ ...EXAMPLE_ENTRY, enabled: false }]).mockResolvedValue([EXAMPLE_ENTRY]);
    const api = makeApi({ catalog, list, update });
    const { get } = mountController(api);
    await waitFor(() => expect(get().model.catalog).toEqual(directory));
    act(() => { void get().actions.credentialCheck!.check!(row.provider, { kind: 'key', id: 'sample-key-id' }); });
    await waitFor(() => expect(catalog).toHaveBeenCalledTimes(2));
    if (late) {
      act(() => get().actions.onRefresh());
      await waitFor(() => expect(catalog).toHaveBeenCalledTimes(3));
      await waitFor(() => expect(get().model.refreshing).toBe(false));
    }
    await act(async () => pending.reject(new ProviderRequestError('SERVICE_UNAVAILABLE', 'catalog', 'dispatched')));
    expect(get().model.providers[0].enabled).toBe(late);
    expect(get().model.writable).toBe(late);
    expect(get().model.catalog).toEqual(late ? directory : null);
    if (late) return;
    const take = vi.fn(() => 'unused');
    act(() => {
      get().actions.onOpenAdd?.();
      get().actions.onOpenAdd?.({ provider: row.provider, method: 'api-key' });
      get().actions.onSubmitKey?.(take);
      get().actions.onUpdate?.({ action: 'save', provider: row.provider, expectedRevision: row.revision,
        settings: { mode: 'selected', models: ['demo'], fallback: [], unlisted: false } });
    });
    expect(get().model.dialog).toBeNull();
    expect(take).not.toHaveBeenCalled();
    expect(api.importKey).not.toHaveBeenCalled();
    expect(update).not.toHaveBeenCalled();
  });

  it('fences overlapping list+catalog generations and clears catalog on list failure', async () => {
    const firstList = deferred<readonly ProviderEntry[]>();
    const firstCatalog = deferred<UserProviderCatalogResult>();
    const secondEntries: ProviderEntry[] = [{ ...EXAMPLE_ENTRY, enabled: false }];
    const emptyCatalog: UserProviderCatalogResult = { choices: [], capabilities: [] };
    const api = makeApi({
      list: vi.fn()
        .mockReturnValueOnce(firstList.promise)
        .mockResolvedValueOnce(secondEntries)
        .mockRejectedValueOnce(new ProviderRequestError('DAEMON_ERROR', 'list', 'dispatched', 'user.provider.list')),
      catalog: vi.fn()
        .mockReturnValueOnce(firstCatalog.promise)
        .mockResolvedValueOnce(emptyCatalog)
        .mockResolvedValueOnce(DECLARED_CATALOG),
    });
    const { get } = mountController(api);
    expect(api.catalog).not.toHaveBeenCalled();
    await act(async () => { firstList.resolve([EXAMPLE_ENTRY]); });
    expect(api.catalog).toHaveBeenCalledTimes(1);

    act(() => { get().actions.onRefresh(); });
    await waitFor(() => expect(get().model.gateway).toBe('running'));
    expect(get().model.providers[0]?.enabled).toBe(false);
    expect(get().model.catalog).toEqual(emptyCatalog);

    await act(async () => { firstCatalog.resolve(DECLARED_CATALOG); });
    expect(get().model.providers[0]?.enabled).toBe(false);
    expect(get().model.catalog).toEqual(emptyCatalog);

    act(() => { get().actions.onRefresh(); });
    await waitFor(() => expect(get().model.gateway).toBe('read-failed'));
    expect(api.catalog).toHaveBeenCalledTimes(2);
    expect(get().model.catalog).toBeNull();
    act(() => { get().actions.onSetEnabled?.({ provider: 'example', scope: 'provider', enabled: true }); });
    expect(api.setEnabled).not.toHaveBeenCalled();
  });
});

describe('switch gating, duplicate-click guard, read-back verification and distinct failures', () => {
  it('blocks duplicate clicks through read-back + refresh with no optimistic UI, then confirms observed state', async () => {
    const writeGate = deferred<void>();
    const postListGate = deferred<readonly ProviderEntry[]>();
    const postCatalogGate = deferred<UserProviderCatalogResult>();
    const api = makeApi({
      list: vi.fn().mockResolvedValueOnce([EXAMPLE_ENTRY]).mockReturnValueOnce(postListGate.promise),
      catalog: vi.fn().mockResolvedValueOnce(DECLARED_CATALOG).mockReturnValueOnce(postCatalogGate.promise),
      setEnabled: vi.fn(() => writeGate.promise),
    });
    const { get } = mountController(api);
    await waitFor(() => expect(get().model.catalog).toEqual(DECLARED_CATALOG));

    act(() => { get().actions.onSetEnabled?.({ provider: 'example', scope: 'provider', enabled: false }); });
    expect(get().model.switchBusy).toBe(true);
    expect(get().model.providers[0]?.enabled).toBe(true);
    expect(api.setEnabled).toHaveBeenCalledTimes(1);

    act(() => { get().actions.onSetEnabled?.({ provider: 'example', scope: 'provider', enabled: false }); });
    expect(api.setEnabled).toHaveBeenCalledTimes(1);

    await act(async () => { writeGate.resolve(undefined); });
    await waitFor(() => expect(api.list).toHaveBeenCalledTimes(2));
    expect(api.catalog).toHaveBeenCalledTimes(1);
    expect(get().model.switchBusy).toBe(true);

    act(() => { get().actions.onSetEnabled?.({ provider: 'example', scope: 'provider', enabled: true }); });
    expect(api.setEnabled).toHaveBeenCalledTimes(1);

    await act(async () => { postListGate.resolve([{ ...EXAMPLE_ENTRY, enabled: false }]); });
    expect(api.catalog).toHaveBeenCalledTimes(2);
    expect(get().model.switchBusy).toBe(true);
    expect(get().model.providers[0]?.enabled).toBe(true);
    await act(async () => { postCatalogGate.resolve(DECLARED_CATALOG); });
    await waitFor(() => expect(get().model.switchBusy).toBe(false));
    expect(get().model.providers[0]?.enabled).toBe(false);
    expect(screen.getByText('已停用。')).toBeInTheDocument();
  });

  it('reports changed or unconfirmed state with refresh guidance and no retry when post-write list keeps old state or drops target', async () => {
    const api = makeApi({
      list: vi.fn()
        .mockResolvedValueOnce([EXAMPLE_ENTRY])
        .mockResolvedValueOnce([EXAMPLE_ENTRY])
        .mockResolvedValueOnce([]),
    });
    const { get } = mountController(api);
    await waitFor(() => expect(get().model.catalog).toEqual(DECLARED_CATALOG));

    act(() => { get().actions.onSetEnabled?.({ provider: 'example', scope: 'provider', enabled: false }); });
    await waitFor(() => expect(get().model.switchBusy).toBe(false));
    expect(api.setEnabled).toHaveBeenCalledTimes(1);
    expect(screen.queryByText('已停用。')).toBeNull();
    expect(screen.getByText(/状态未确认/)).toBeInTheDocument();
    dismissToasts();

    act(() => { get().actions.onSetEnabled?.({ provider: 'example', scope: 'key', keyId: 'sample-key-id', enabled: false }); });
    await waitFor(() => expect(get().model.switchBusy).toBe(false));
    expect(api.setEnabled).toHaveBeenCalledTimes(2);
    expect(screen.queryByText('已停用。')).toBeNull();
    expect(screen.getByText(/已不存在/)).toBeInTheDocument();
  });

  it.each([
    ['provider', false], ['provider', true], ['key', false], ['key', true],
  ] as const)('confirms disabling a %s only when its refreshed state is known (canSetEnabled: %s)', async (scope, canSetEnabled) => {
    const keyId = EXAMPLE_ENTRY.keys[0]!.keyId;
    const target = scope === 'provider'
      ? { provider: EXAMPLE_ENTRY.provider, scope, enabled: false }
      : { provider: EXAMPLE_ENTRY.provider, scope, keyId, enabled: false };
    const refreshedEntry = scope === 'provider'
      ? { ...EXAMPLE_ENTRY, enabled: false }
      : { ...EXAMPLE_ENTRY, keys: EXAMPLE_ENTRY.keys.map((key) => key.keyId === keyId ? { ...key, enabled: false } : key) };
    const refreshedCatalog = {
      ...DECLARED_CATALOG,
      capabilities: DECLARED_CATALOG.capabilities.map((cap) => {
        if (cap.provider !== EXAMPLE_ENTRY.provider) return cap;
        return scope === 'provider' ? { ...cap, canSetEnabled } : {
          ...cap, keys: cap.keys.map((key) => key.keyId === keyId ? { ...key, canSetEnabled } : key),
        };
      }),
    };
    const api = makeApi({
      list: vi.fn().mockResolvedValueOnce([EXAMPLE_ENTRY]).mockResolvedValueOnce([refreshedEntry]),
      catalog: vi.fn().mockResolvedValueOnce(DECLARED_CATALOG).mockResolvedValueOnce(refreshedCatalog),
    });
    const { get } = mountController(api);
    await waitFor(() => expect(get().model.catalog).toEqual(DECLARED_CATALOG));
    act(() => { get().actions.onSetEnabled?.(target); });
    await waitFor(() => expect(get().model.catalog).toEqual(refreshedCatalog));
    await waitFor(() => expect(get().model.switchBusy).toBe(false));
    expect(api.setEnabled).toHaveBeenCalledExactlyOnceWith(target);
    if (canSetEnabled) {
      expect(screen.getByText('已停用。')).toBeVisible();
      expect(screen.queryByText(/状态未确认/)).toBeNull();
    } else {
      expect(screen.getByText(/状态未确认.*请刷新列表核对/)).toBeVisible();
      expect(screen.queryByText('已停用。')).toBeNull();
    }
  });

  it.each(['leave', 'reconnect'] as const)('stops the refresh notice from reading old accounts after %s', async (change) => {
    const running = async () => ({
      tool: 'magpie', state: 'installed', service: 'running', version: '0.1.6569',
      automatic: false, compatibility: 'supported', platform: 'Darwin/arm64',
    } as const);
    const api = makeApi({ tools: { inspect: vi.fn(running) }, impact: vi.fn(async () => proposed) });
    const other = makeApi({ tools: { inspect: vi.fn(running) } });
    function Device() {
      const [current, setCurrent] = useState<ProviderAccountsApi | null>(api);
      return <>
        <button onClick={() => setCurrent(change === 'leave' ? null : other)}>离开原连接</button>
        {current && <LocalModelAccounts api={current} />}
      </>;
    }
    renderWithNotifications(<Device />);
    fireEvent.click(await screen.findByRole('switch', { name: '切换 example 启用状态' }));
    fireEvent.click(await reviewedDisable());
    const refresh = await screen.findByRole('button', { name: '刷新列表' });
    expect(api.setEnabled).toHaveBeenCalledTimes(1);
    await act(async () => { fireEvent.click(refresh); });
    expect(api.list).toHaveBeenCalledTimes(3);
    expect(api.catalog).toHaveBeenCalledTimes(3);
    await act(async () => { fireEvent.click(screen.getByText('离开原连接')); });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '刷新列表' })); });
    expect.soft(api.tools?.inspect).toHaveBeenCalledTimes(3);
    expect.soft(api.list).toHaveBeenCalledTimes(3);
    expect.soft(api.catalog).toHaveBeenCalledTimes(3);
    expect(api.setEnabled).toHaveBeenCalledTimes(1);
    const expected = change === 'leave' ? 0 : 1;
    expect(other.tools?.inspect).toHaveBeenCalledTimes(expected);
    expect(other.list).toHaveBeenCalledTimes(expected);
    expect(other.catalog).toHaveBeenCalledTimes(expected);
    expect(screen.getByText('刷新列表暂不可用。')).toBeVisible();
  });

  it('never dispatches on account scope or false canSetEnabled capability booleans', async () => {
    const noSwitchCatalog: UserProviderCatalogResult = {
      ...DECLARED_CATALOG,
      capabilities: DECLARED_CATALOG.capabilities.map((cap) => ({
        ...cap,
        canSetEnabled: false,
        keys: cap.keys.map((key) => ({ ...key, canSetEnabled: false })),
      })),
    };
    const api = makeApi({ catalog: vi.fn(async () => noSwitchCatalog) });
    const { get } = mountController(api);
    await waitFor(() => expect(get().model.catalog).toEqual(noSwitchCatalog));

    const blocked: Array<[unknown, string]> = [
      [{ provider: 'example', scope: 'account', accountId: 'acct-1', enabled: false }, '切换账号状态暂不可用。'],
      [{ provider: 'example', scope: 'provider', enabled: false }, '切换 example 状态暂不可用。'],
      [{ provider: 'example', scope: 'key', keyId: 'sample-key-id', enabled: false }, '切换 Key 状态暂不可用。'],
      [{ provider: 'example-managed', scope: 'provider', enabled: false }, '切换 example-managed 状态暂不可用。'],
    ];
    for (const [target, toast] of blocked) {
      act(() => { get().actions.onSetEnabled?.(target as UserProviderSetEnabledParams); });
      expectUnavailableToast(toast);
      dismissToasts();
    }
    expect(api.setEnabled).not.toHaveBeenCalled();
  });

  it('keeps runtime refusal, UNSUPPORTED_CAPABILITY, MODEL_CONFIGURATION_CONFLICT and uncertain outcome distinct without auto-retry', async () => {
    const setEnabled = vi.fn()
      .mockRejectedValueOnce(new ProviderRequestError('METHOD_NOT_FOUND', 'set-enabled', 'not-dispatched', 'user.provider.setEnabled'))
      .mockRejectedValueOnce(new ProviderRequestError('UNSUPPORTED_CAPABILITY', 'set-enabled', 'dispatched', 'user.provider.setEnabled'))
      .mockRejectedValueOnce(new ProviderRequestError('MODEL_CONFIGURATION_CONFLICT', 'set-enabled', 'dispatched', 'user.provider.setEnabled'))
      .mockRejectedValueOnce(new ProviderRequestError('SUBMIT_OUTCOME_UNKNOWN', 'set-enabled', 'dispatched', 'user.provider.setEnabled'));
    const api = makeApi({ setEnabled });
    const { get } = mountController(api);
    await waitFor(() => expect(get().model.catalog).toEqual(DECLARED_CATALOG));

    await act(async () => { get().actions.onSetEnabled?.({ provider: 'example', scope: 'provider', enabled: false }); });
    await waitFor(() => expectUnavailableToast('切换 example 状态暂不可用。'));
    expect(get().model.outcomeUnknown).toBe(false);
    dismissToasts();

    await act(async () => { get().actions.onSetEnabled?.({ provider: 'example', scope: 'key', keyId: 'sample-key-id', enabled: false }); });
    expect(await screen.findByText('这个版本的 Magpie 做不了这项修改。请更新 Magpie，或在 Magpie 里修改。')).toBeInTheDocument();
    expect(get().model.outcomeUnknown).toBe(false);
    dismissToasts();

    await act(async () => { get().actions.onSetEnabled?.({ provider: 'example', scope: 'key', keyId: 'sample-key-id', enabled: false }); });
    expect(await screen.findByText(/不允许更改此项状态/)).toBeInTheDocument();
    expect(get().model.outcomeUnknown).toBe(false);
    await waitFor(() => expect(api.list).toHaveBeenCalledTimes(2));
    expect(api.catalog).toHaveBeenCalledTimes(2);
    dismissToasts();

    await act(async () => { get().actions.onSetEnabled?.({ provider: 'example', scope: 'provider', enabled: false }); });
    await waitFor(() => expect(get().model.outcomeUnknown).toBe(true));

    act(() => { get().actions.onSetEnabled?.({ provider: 'example', scope: 'provider', enabled: false }); });
    expect(setEnabled).toHaveBeenCalledTimes(4);

    act(() => { get().actions.onRefresh(); });
    await waitFor(() => expect(get().model.outcomeUnknown).toBe(false));
  });

  it('ignores a late switch reply after connection change and resets catalog and switchBusy', async () => {
    const writeGate = deferred<void>();
    const first = makeApi({ setEnabled: vi.fn(() => writeGate.promise) });
    const { catalog: _c, setEnabled: _s, ...second } = makeApi({
      list: vi.fn(async () => [{ ...EXAMPLE_ENTRY, provider: 'other' }]),
    });
    const { get, swap } = mountController(first);
    await waitFor(() => expect(get().model.catalog).toEqual(DECLARED_CATALOG));

    act(() => { get().actions.onSetEnabled?.({ provider: 'example', scope: 'provider', enabled: false }); });
    expect(get().model.switchBusy).toBe(true);

    swap(second);
    await waitFor(() => expect(get().model.catalog).toBeUndefined());
    expect(get().model.switchBusy).toBe(false);

    await act(async () => { writeGate.resolve(undefined); });
    expect(first.list).toHaveBeenCalledTimes(1);
    expect(first.catalog).toHaveBeenCalledTimes(1);
  });
});

describe('capability-gated target denial on manual submission with secret hygiene', () => {
  it('denies manual key, subscription and remove actions when catalog capability booleans are false, with neutral copy and no secret leak', async () => {
    const consoleSpies = (['log', 'info', 'warn', 'error', 'debug'] as const).map((level) =>
      vi.spyOn(console, level).mockImplementation(() => undefined),
    );
    const SECRET = 'sk-managed-deny-secret-9981';
    const api = makeApi();
    const { get } = mountController(api);
    await waitFor(() => expect(get().model.catalog).toEqual(DECLARED_CATALOG));

    let cleared = false;
    act(() => { get().actions.onOpenAdd?.(); });
    act(() => { get().actions.onChangeAdd({ provider: 'example-managed', method: 'api-key' }); });
    act(() => { get().actions.onSubmitKey?.(() => { cleared = true; return SECRET; }); });
    expect(cleared).toBe(true);
    expect(api.importKey).not.toHaveBeenCalled();
    const keyDialog = get().model.dialog;
    expect(keyDialog?.kind === 'add' ? keyDialog.error : null).toBe('当前服务商不允许此操作。');
    expect(document.body.innerHTML).not.toContain(SECRET);

    act(() => { get().actions.onChangeAdd({ provider: 'example-managed', method: 'subscription' }); });
    act(() => { get().actions.onBeginLogin?.(); });
    expect(api.beginLogin).not.toHaveBeenCalled();
    const loginDialog = get().model.dialog;
    expect(loginDialog?.kind === 'add' ? loginDialog.error : null).toBe('当前服务商不允许此操作。');

    act(() => { get().actions.onCloseDialog(); });
    act(() => { get().actions.onAskRemove?.('example-managed', { kind: 'key', id: 'managed-key-id' }); });
    expect(get().model.dialog).toBeNull();
    expect(api.removeCredential).not.toHaveBeenCalled();
    expect(screen.getByText('当前服务商不允许此操作。')).toBeInTheDocument();

    const consoleText = consoleSpies.flatMap((s) => s.mock.calls.flat().map(String)).join('\n');
    expect(consoleText).not.toContain(SECRET);
  });
});

const snapshot = contractExamples('user.provider.impact').find(item => item.kind === 'success')!.result as unknown as
  import('../../../src/client/generated/types').UserProviderImpactResult;
const proposed = { ...snapshot, action: 'disable' as const, provider: 'example', scope: 'provider' as const,
  affected: [{ agentId: 'agent-a', main: true, member: 'main', model: 'example/demo' }],
  possible: [{ agentId: 'agent-b', main: false, member: 'second', model: 'group/all', reason: 'routing' as const }],
  complete: false, change: 'write' as const };
const gatewayTools = { inspect: vi.fn(async () => ({
  tool: 'magpie', state: 'installed', service: 'running', version: '0.1.6569',
  automatic: false, compatibility: 'supported', platform: 'Darwin/arm64',
} as const)) };

it('F16.05 #3456 requires review and preserves the exact version on disable', async () => {
  const api = makeApi({ tools: gatewayTools, impact: vi.fn(async () => proposed) });
  renderWithNotifications(<LocalModelAccounts api={api} />);
  const toggle = await screen.findByRole('switch', { name: '切换 example 启用状态' });
  fireEvent.click(toggle);
  expect(await screen.findByText('会失去所选模型')).toBeVisible();
  expect(screen.getByText(/agent-a/)).toBeVisible();
  expect(screen.getByText(/agent-b/)).toBeVisible();
  expect(screen.getByText(/主 Agent 可能无法继续回答/)).toBeVisible();
  expect(screen.getByText(/可能还有其他 Agent/)).toBeVisible();
  expect(api.setEnabled).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '取消' }));
  expect(api.setEnabled).not.toHaveBeenCalled();
  expect(toggle).toBeVisible();
  expect(toggle).toHaveAttribute('aria-checked', 'true');
  fireEvent.click(toggle);
  fireEvent.click(await reviewedDisable());
  await waitFor(() => expect(api.setEnabled).toHaveBeenCalledExactlyOnceWith({
    provider: 'example', scope: 'provider', enabled: false, impactVersion: proposed.impactVersion,
  }));
});

it.each(['unsupported', 'mismatch', 'stale'] as const)('F16.05 #3456 refuses unreviewed changes on %s', async reason => {
  const api = makeApi({ tools: gatewayTools,
    impact: reason === 'unsupported' ? undefined : vi.fn(async () => reason === 'mismatch'
      ? { ...proposed, provider: 'other' } : proposed),
    setEnabled: vi.fn(async () => { throw new ProviderRequestError('PREVIEW_STALE', 'set-enabled', 'dispatched'); }),
  });
  renderWithNotifications(<LocalModelAccounts api={api} />);
  fireEvent.click(await screen.findByRole('switch', { name: '切换 example 启用状态' }));
  if (reason === 'stale') {
    fireEvent.click(await reviewedDisable());
    expect(await screen.findByText(/影响范围已变化/)).toBeVisible();
    expect(api.setEnabled).toHaveBeenCalledTimes(1);
  } else {
    expect(await screen.findByText(/无法核对影响/)).toBeVisible();
    expect(api.setEnabled).not.toHaveBeenCalled();
  }
});

it.each([
  ['managed-account', '此项受管理，不能在这里停用。'],
  ['change-unsupported', '当前网关不能执行此操作，请检查网关版本。'],
] as const)('F16.05 #3456 explains %s without submitting a change', async (refusal, message) => {
  const api = makeApi({ tools: gatewayTools, impact: vi.fn(async () => ({ ...proposed, refusal })) });
  renderWithNotifications(<LocalModelAccounts api={api} />);
  fireEvent.click(await screen.findByRole('switch', { name: '切换 example 启用状态' }));
  expect(await screen.findByText(message)).toBeVisible();
  const confirm = screen.getByRole('button', { name: '确认停用' });
  expect(confirm).toBeDisabled();
  fireEvent.click(confirm);
  expect(api.setEnabled).not.toHaveBeenCalled();
});

it.each([
  [{ impactAfter: 'unknown' as const }, /模型可用性尚未核实/],
  [{ unavailable: proposed.affected }, /以下成员已失去所选模型，请重新选择。agent-a · main · example\/demo/],
] as const)('F16.05 #3456 checks the chosen key before removal and reports %j', async (result, message) => {
  const impact = vi.fn(async () => ({ ...proposed, action: 'logout' as const, scope: 'key' as const,
    keyId: 'sample-key-id', lastEnabled: 'yes' as const }));
  const api = makeApi({ tools: gatewayTools, impact,
    removeCredential: vi.fn(async () => result) });
  renderWithNotifications(<LocalModelAccounts api={api} />);
  fireEvent.click(await screen.findByRole('button', { name: /example(?!-managed)/ }));
  fireEvent.click(screen.getByRole('button', { name: /Key .*操作菜单/ }));
  fireEvent.click(screen.getByRole('menuitem', { name: '删除 Key' }));
  expect(await screen.findByText(/最后一个启用的凭据/)).toBeVisible();
  expect(impact).toHaveBeenCalledWith(
    { action: 'logout', provider: 'example', scope: 'key', keyId: 'sample-key-id' },
    expect.objectContaining({ signal: expect.any(AbortSignal) }));
  expect(api.removeCredential).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '确认删除 Key' }));
  await waitFor(() => expect(api.removeCredential).toHaveBeenCalledExactlyOnceWith(
    'example', { kind: 'key', id: 'sample-key-id' }, proposed.impactVersion));
  expect(await screen.findByText(message)).toBeVisible();
});

it('F16.05 #3456 discards the previous connection’s late preview', async () => {
  const delayed = deferred<typeof proposed>();
  const first = makeApi({ tools: gatewayTools, impact: vi.fn(() => delayed.promise) });
  const second = makeApi({ tools: gatewayTools });
  function Device() {
    const [api, setApi] = useState(first);
    return <>
      <button onClick={() => setApi(second)}>换设备</button>
      <LocalModelAccounts api={api} />
    </>;
  }
  renderWithNotifications(<Device />);
  const change = screen.getByText('换设备');
  fireEvent.click(await screen.findByRole('switch', { name: '切换 example 启用状态' }));
  expect(await screen.findByText(/正在核对本机/)).toBeVisible();
  fireEvent.click(change);
  await act(async () => delayed.resolve(proposed));
  expect(screen.queryByText(/agent-a/)).toBeNull();
  expect(first.setEnabled).not.toHaveBeenCalled();
  expect(second.setEnabled).not.toHaveBeenCalled();
});

it.each(['list', 'catalog'] as const)('F16.05 keeps the disable result when %s readback fails', async failure => {
  const list = vi.fn().mockResolvedValueOnce([EXAMPLE_ENTRY]);
  const catalog = vi.fn().mockResolvedValueOnce(DECLARED_CATALOG);
  const result = failure === 'list' ? { unavailable: proposed.affected } : { impactAfter: 'unknown' as const };
  if (failure === 'list') list.mockRejectedValue(new ProviderRequestError('SERVICE_UNAVAILABLE', 'list', 'dispatched'));
  else {
    list.mockResolvedValue([{ ...EXAMPLE_ENTRY, enabled: false }]);
    catalog.mockRejectedValue(new ProviderRequestError('SERVICE_UNAVAILABLE', 'catalog', 'dispatched'));
  }
  const api = makeApi({ tools: gatewayTools, list, catalog, impact: vi.fn(async () => proposed),
    setEnabled: vi.fn(async () => result) });
  renderWithNotifications(<LocalModelAccounts api={api} />);
  fireEvent.click(await screen.findByRole('switch', { name: '切换 example 启用状态' }));
  fireEvent.click(await reviewedDisable());
  const message = await screen.findByText(/当前开关状态未确认/);
  expect(message).toHaveTextContent(failure === 'list' ? 'agent-a · main · example/demo' : '模型可用性尚未核实');
  expect(message).not.toHaveTextContent('已停用。');
  expect(api.setEnabled).toHaveBeenCalledExactlyOnceWith({
    provider: 'example', scope: 'provider', enabled: false, impactVersion: proposed.impactVersion,
  });
});

it('F16.05 pauses disable while refreshing and resumes after a successful read', async () => {
  const read = deferred<ProviderEntry[]>();
  const list = vi.fn().mockResolvedValueOnce([EXAMPLE_ENTRY]).mockReturnValueOnce(read.promise);
  const api = makeApi({ tools: gatewayTools, list, impact: vi.fn(async () => proposed) });
  renderWithNotifications(<LocalModelAccounts api={api} />);
  const toggle = await screen.findByRole('switch', { name: '切换 example 启用状态' });
  fireEvent.click(screen.getByRole('button', { name: '刷新' }));
  expect(toggle).toBeDisabled();
  fireEvent.click(toggle);
  expect(api.impact).not.toHaveBeenCalled();
  expect(api.setEnabled).not.toHaveBeenCalled();
  await act(async () => read.resolve([EXAMPLE_ENTRY]));
  fireEvent.click(screen.getByRole('switch', { name: '切换 example 启用状态' }));
  await reviewedDisable();
  expect(api.impact).toHaveBeenCalledTimes(1);
  expect(api.setEnabled).not.toHaveBeenCalled();
});

it.each([
  ['key', '停用', 'second-id', 'Key 2', true],
  ['key', '删除 Key', 'second-id', 'Key 2', true],
  ['account', '退出账号', 'second-id', '账号登录 2', true],
  ['key', '删除 Key', 'hidden value', 'Key #2', false],
] as const)('F16.05 reviews the selected %s row for %s (%s)', async (kind, action, id, label, masked) => {
  const ids = ['first-id', id];
  const keys = ids.map(keyId => ({ keyId, enabled: true, canSetEnabled: true, canRemove: true }));
  const accounts = ids.map(accountId => ({ accountId, enabled: true, canSetEnabled: false, canRemove: true }));
  const provider = 'example';
  const entry = { ...EXAMPLE_ENTRY, accounts, keys };
  const catalog = {
    choices: [], capabilities: [{ provider, accounts, keys, canSetEnabled: true, canImportKey: true, canAddAccount: true }],
    directory: { presets: [], providers: [{ name: 'Example API', provider, subscription: kind === 'account' }] },
  };
  const impact = vi.fn().mockImplementation(async target => ({ ...proposed, ...target }));
  const api = makeApi({ tools: gatewayTools, list: async () => [entry], catalog: async () => catalog, impact });
  renderWithNotifications(<LocalModelAccounts api={api} />);
  const mask = await screen.findByRole('button', { name: '账号打码' });
  if (masked) fireEvent.click(mask);
  fireEvent.click(screen.getByRole('button', { name: /Example API/ }));
  const type = kind === 'key' ? 'Key' : '账号登录';
  if (action === '停用') fireEvent.click(screen.getByRole('switch', { name: '切换 example Key ' + label + ' 启用状态' }));
  else {
    fireEvent.click(screen.getByRole('button', { name: type + ' ' + label + ' 操作菜单' }));
    fireEvent.click(screen.getByRole('menuitem', { name: action }));
  }
  const dialog = await screen.findByRole('dialog', { name: action + '前核对影响' });
  expect(dialog).toHaveTextContent('example · ' + label);
  expect(dialog).not.toHaveTextContent(id);
  const confirm = await screen.findByRole('button', { name: '确认' + action });
  await waitFor(() => expect(confirm).toBeEnabled());
  fireEvent.click(confirm);
  if (action === '停用') expect(api.setEnabled).toHaveBeenCalledExactlyOnceWith({
    provider, scope: 'key', keyId: id, enabled: false, impactVersion: proposed.impactVersion,
  });
  else expect(api.removeCredential).toHaveBeenCalledExactlyOnceWith(provider, { kind, id }, proposed.impactVersion);
});

it('F16.05 offers a return after a refused removal without resubmitting', async () => {
  const api = makeApi({ tools: gatewayTools,
    impact: vi.fn().mockImplementation(async target => ({ ...proposed, ...target })),
    removeCredential: vi.fn().mockRejectedValue(
      new ProviderRequestError('METHOD_NOT_CALLABLE', 'remove', 'not-dispatched', 'user.provider.logout')),
  });
  renderWithNotifications(<LocalModelAccounts api={api} />);
  fireEvent.click(await screen.findByRole('button', { name: /example(?!-managed)/ }));
  fireEvent.click(screen.getByRole('button', { name: /Key .*操作菜单/ }));
  fireEvent.click(screen.getByRole('menuitem', { name: '删除 Key' }));
  await screen.findByText('会失去所选模型');
  fireEvent.click(screen.getByRole('button', { name: '确认删除 Key' }));
  const back = await screen.findByRole('button', { name: '返回列表' });
  expectUnavailableToast('删除账号或 Key暂不可用。');
  expect(screen.queryByRole('button', { name: '确认删除 Key' })).toBeNull();
  fireEvent.click(back);
  expect(screen.queryByRole('dialog', { name: '删除 Key前核对影响' })).toBeNull();
  expect(api.removeCredential).toHaveBeenCalledTimes(1);
});
