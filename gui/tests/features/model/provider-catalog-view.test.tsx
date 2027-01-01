/**
 * Decision record (ppx-p4-view, 2026-12-12):
 * - Focused behavioral and CSS regression tests for ProviderKeysView with generated `user.provider.catalog`
 *   and `user.provider.setEnabled` interfaces, driven strictly by contract examples.
 * - Distinguishes `catalog: undefined` (legacy manual actions allowed, no switches), `catalog: null`
 *   (modern pending/failed read: denies mutations and credential collection until refresh), and loaded
 *   catalog (single Add button, grouped searchable tiles, exact per-target capability enforcement).
 */
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { act, waitFor, fireEvent, screen, within } from '@testing-library/react';
import { useLayoutEffect, useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import type {
  UserProviderCatalogResult,
  UserProviderListResult,
  UserProviderSetEnabledParams,
} from '../../../src/client/generated/types';
import { DomainError } from '../../../src/client';
import { contractExamples } from '../../../src/dev/contract-mock/index.ts';
import {
  ProviderKeysView,
  toProviderRows,
  type ProviderEntry,
  type ProviderKeysActions,
  type ProviderKeysViewModel,
} from '../../../src/features/model';
import { expectUnavailableToast, renderWithNotifications } from '../../support/notify-harness';

const GUI_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '../../..');

function isCatalogResult(value: unknown): value is UserProviderCatalogResult {
  return (
    value !== null
    && typeof value === 'object'
    && 'choices' in value
    && Array.isArray(value.choices)
    && 'capabilities' in value
    && Array.isArray(value.capabilities)
  );
}

function isListResult(value: unknown): value is UserProviderListResult {
  return value !== null && typeof value === 'object' && 'providers' in value && Array.isArray(value.providers);
}

function contractCatalog(name: 'accepted' | 'empty' | 'directory'): UserProviderCatalogResult {
  const found = contractExamples('user.provider.catalog').find((item) => item.name === name);
  if (!found || !('result' in found) || !isCatalogResult(found.result)) {
    throw new Error(`Missing contract example user.provider.catalog:${name}`);
  }
  return found.result;
}

function contractList(): readonly ProviderEntry[] {
  const found = contractExamples('user.provider.list').find((item) => item.name === 'accepted');
  if (!found || !('result' in found) || !isListResult(found.result)) {
    throw new Error('Missing contract example user.provider.list:accepted');
  }
  return found.result.providers;
}

const ACCEPTED_CATALOG = contractCatalog('accepted');
const EMPTY_CATALOG = contractCatalog('empty');
const ACCEPTED_LIST = contractList();
const MANAGED_CAP = ACCEPTED_CATALOG.capabilities[1]!;
const SUB_CHOICE = ACCEPTED_CATALOG.choices.find((item) => item.kind === 'subscription')!;

const MANAGED_ROW: ProviderEntry = {
  provider: MANAGED_CAP.provider,
  enabled: true,
  accounts: [],
  keys: MANAGED_CAP.keys.map((key) => ({ keyId: key.keyId, enabled: true })),
};

const SUB_ROW: ProviderEntry = {
  provider: SUB_CHOICE.provider,
  enabled: true,
  accounts: [{ accountId: 'acct-1', enabled: true }],
  keys: [],
};

function dismissToasts() {
  for (const button of screen.queryAllByRole('button', { name: '关闭提示' })) fireEvent.click(button);
}

function makeModel(overrides: Partial<ProviderKeysViewModel> = {}): ProviderKeysViewModel {
  return {
    gateway: 'running',
    refreshing: false,
    outcomeUnknown: false,
    providers: toProviderRows(ACCEPTED_LIST, new Set()),
    dialog: null,
    canAdd: true,
    canImportKey: true,
    canLogin: true,
    writable: true,
    canRemove: true,
    catalog: ACCEPTED_CATALOG,
    switchBusy: false,
    ...overrides,
  };
}

function makeActions(overrides: Partial<ProviderKeysActions> = {}): ProviderKeysActions {
  return {
    onRefresh: vi.fn(),
    onToggle: vi.fn(),
    onOpenAdd: vi.fn(),
    onChangeAdd: vi.fn(),
    onSubmitKey: vi.fn(),
    onBeginLogin: vi.fn(),
    onSubmitCallback: vi.fn(),
    onCancelLogin: vi.fn(),
    onRecheckLogin: vi.fn(),
    onRetryLogin: vi.fn(),
    onCopyCode: vi.fn(),
    onAskRemove: vi.fn(),
    onConfirmRemove: vi.fn(),
    onCloseDialog: vi.fn(),
    onSetEnabled: vi.fn(),
    ...overrides,
  };
}

function renderView(initialModel: ProviderKeysViewModel, initialActions: ProviderKeysActions) {
  let setProps!: (next: { readonly model: ProviderKeysViewModel; readonly actions: ProviderKeysActions }) => void;
  function Shell() {
    const [props, setState] = useState({ model: initialModel, actions: initialActions });
    setProps = setState;
    return <ProviderKeysView model={props.model} actions={props.actions} />;
  }
  const result = renderWithNotifications(<Shell />);
  return {
    ...result,
    update(model: ProviderKeysViewModel, actions: ProviderKeysActions) {
      act(() => setProps({ model, actions }));
    },
  };
}

describe('catalog add flow', () => {
  it('keeps the first selection made as soon as the directory appears', () => {
    const catalog = { ...ACCEPTED_CATALOG, directory: { providers: [], presets: [] } };
    const model = makeModel({ catalog, providers: toProviderRows([...ACCEPTED_LIST, MANAGED_ROW], new Set()) });
    function FirstClick() {
      useLayoutEffect(() => {
        screen.getByRole('button', { name: '选择' }).click();
      }, []);
      return <ProviderKeysView model={model} actions={makeActions()} />;
    }
    renderWithNotifications(<FirstClick />);
    expect(screen.getByRole('checkbox', { name: '选择 example' })).not.toBeChecked();
    expect(screen.queryByRole('switch')).toBeNull();
  });

  it('F16.02 F16.03 opens AI setup from the directory and restores focus on cancel', async () => {
    renderView(makeModel({ catalog: contractCatalog('directory') }), makeActions({ onUpdate: vi.fn() }));
    const add = screen.getByRole('button', { name: '接入新的 AI' });
    expect(screen.getByRole('heading', { name: '接入 AI' })).toBeVisible();
    fireEvent.click(add);
    const sheet = within(screen.getByRole('region', { name: '添加供应商' }));
    expect(sheet.getByRole('heading', { name: '接入新的 AI' })).toBeVisible();
    fireEvent.keyDown(sheet.getByRole('searchbox'), { key: 'Escape' });
    await waitFor(() => expect(add).toHaveFocus());
  });

  it('F16.10 #3460 validates the host before passing a custom configuration through a single explicit action and clears the secret input', () => {
    const onUpdate = vi.fn();
    renderView(makeModel({ catalog: contractCatalog('directory') }), makeActions({ onUpdate }));
    fireEvent.click(screen.getByRole('button', { name: '添加供应商' }));
    fireEvent.click(screen.getByRole('button', { name: '自定义供应商' }));
    const dialog = within(screen.getByRole('dialog', { name: '自定义供应商' }));
    fireEvent.change(dialog.getByLabelText('名称'), { target: { value: 'Sample' } });
    fireEvent.change(dialog.getByLabelText('ID'), { target: { value: 'sample' } });
    const entered = dialog.getByLabelText('ID') as HTMLInputElement;
    const address = dialog.getByLabelText('Base URL');
    const key = dialog.getByLabelText('API 密钥');
    fireEvent.change(key, { target: { value: 'example-not-a-credential' } });
    fireEvent.change(dialog.getByLabelText('模型'), { target: { value: 'alpha,beta' } });
    for (const [value, reason] of [
      ['https://', '域名或 IP 地址'], ['https:///v1', '域名或 IP 地址'], ['https://:8080', '域名或 IP 地址'],
      ['http://example.com', 'HTTPS'], ['https://example.com:99999', '端口'], ['https://[::1]:0', '端口'],
      ['https://example.com:port', '端口'], ['https://example.com:', '端口'], ['https://user@host', '账号'],
    ]) {
      fireEvent.change(address, { target: { value } });
      fireEvent.click(dialog.getByRole('button', { name: '保存' }));
      expect(onUpdate).not.toHaveBeenCalled();
      const alert = dialog.getByRole('alert');
      expect(alert).toHaveTextContent(reason);
      expect(address).toHaveAttribute('aria-invalid', 'true');
      expect(address).toHaveAttribute('aria-errormessage', alert.id);
      expect(key).toHaveValue('example-not-a-credential');
      expect(dialog.getByLabelText('模型')).toHaveValue('alpha,beta');
      expect(dialog.getByLabelText('名称')).toHaveValue('Sample');
      expect(address).toHaveFocus();
      expect(entered).toHaveValue('sample');
    }
    fireEvent.change(address, { target: { value: `https://${entered.value}/v1` } });
    expect(address).not.toHaveAttribute('aria-invalid', 'true');
    expect(dialog.queryByRole('alert')).toBeNull();
    expect(onUpdate).not.toHaveBeenCalled();
    fireEvent.click(dialog.getByRole('button', { name: '保存' }));
    expect(onUpdate).toHaveBeenCalledOnce();
    expect(onUpdate).toHaveBeenCalledWith({
      provider: 'sample', action: 'create', secret: 'example-not-a-credential',
      custom: { label: 'Sample', baseUrl: 'https://sample/v1', models: ['alpha', 'beta'], protocol: 'chat' },
    });
    expect(key).toHaveValue('');
  });

  type Pi = NonNullable<ProviderKeysActions['pi']>;
  function openPi(inspect: NonNullable<Pi['tools']>['inspect'], models: Pi['models']) {
    const catalog = contractCatalog('directory');
    const actions = makeActions({ pi: { tools: { inspect }, models } });
    renderView(makeModel({
      catalog, providers: toProviderRows(ACCEPTED_LIST, new Set(['example']), catalog.directory),
    }), actions);
    const dialog = within(screen.getByRole('dialog', { name: 'Example API' }));
    const toggle = dialog.getByRole('button', { name: '项目 · Pi' });
    fireEvent.click(toggle);
    return { dialog, actions, toggle };
  }

  const installedPi = { tool: 'pi', state: 'installed', compatibility: 'supported', version: '1.0.0' };
  const modelMethod = 'user.provider.models';
  function readError(reason?: string, dispatch: 'not-dispatched' | 'unknown' | 'dispatched' = 'not-dispatched',
    method = modelMethod) {
    return new DomainError(reason ? 'SERVICE_UNAVAILABLE' : 'INVALID_ARGUMENT', 'PRIVATE-ERROR', { reason }, {
      dispatch, status: reason ? 503 : 400, method: modelMethod, requestId: 'read-models', catalogDigest: null,
      attempts: 1, startedAt: 0, durationMs: 1,
    }, method);
  }

  it.each([{ state: 'failed' }, { state: 'installed', compatibility: 'unknown' }])(
    'F16.10 #3455 retries an inconclusive Pi probe without reading or authorizing %j', async row => {
      const inspect = vi.fn().mockResolvedValueOnce({ tool: 'pi', ...row }).mockResolvedValue(installedPi);
      const models = vi.fn().mockResolvedValue({ models: [] });
      const { dialog, actions } = openPi(inspect, models);
      expect(await dialog.findByText(/暂时无法确认本机 Pi/)).toBeVisible();
      expect(dialog.queryByRole('button', { name: '查看安装指引' })).toBeNull();
      expect(dialog.queryByRole('button', { name: '授权 Pi 使用此供应商' })).toBeNull();
      expect(actions.onOpenAdd).not.toHaveBeenCalled();
      expect(models).not.toHaveBeenCalled();
      fireEvent.click(dialog.getByRole('button', { name: '检查连接' }));
      expect(await dialog.findByText('网关可读。')).toBeVisible();
      expect(inspect).toHaveBeenCalledTimes(2);
      expect(models).toHaveBeenCalledOnce();
    },
  );

  it.each([
    ['gateway-offline', '模型网关没有运行'], ['gateway-identity', '网关的身份核对失败'],
  ])('F16.10 #3455 distinguishes %s without permission fallback', async (reason, copy) => {
    const models = vi.fn().mockRejectedValue(readError(reason));
    const { dialog } = openPi(vi.fn().mockResolvedValue(installedPi), models);
    expect(await dialog.findByText(new RegExp(copy))).toBeVisible();
    expect(dialog.queryByText(/PRIVATE-ERROR/)).toBeNull();
    expect(dialog.queryByRole('button', { name: '允许并读取模型' })).toBeNull();
    expect(models).toHaveBeenCalledOnce();
  });

  it.each([readError(undefined, 'unknown'), readError(undefined, 'dispatched'),
    readError(undefined, 'not-dispatched', 'user.provider.list')])(
    'F16.10 #3455 refuses to relax a model read with an unrelated or uncertain receipt %#', async error => {
      const models = vi.fn().mockRejectedValue(error);
      const { dialog } = openPi(vi.fn().mockResolvedValue(installedPi), models);
      expect(await dialog.findByText(/请求被拒绝/)).toBeVisible();
      expect(dialog.queryByRole('button', { name: '允许并读取模型' })).toBeNull();
      expect(models).toHaveBeenCalledOnce();
    },
  );

  it('F16.10 #3455 cancels a refused model read and permits just one explicit retry before reopening', async () => {
    const models = vi.fn().mockRejectedValueOnce(readError()).mockRejectedValueOnce(readError())
      .mockResolvedValue({ models: [] });
    const { dialog, toggle } = openPi(vi.fn().mockResolvedValue(installedPi), models);
    expect(await dialog.findByText(/后台未接受这次读取参数/)).toBeVisible();
    const allow = { name: '允许并读取模型' };
    const cancelled = dialog.getByRole('button', allow);
    fireEvent.click(toggle);
    fireEvent.click(cancelled);
    expect(models).toHaveBeenCalledOnce();
    fireEvent.click(toggle);
    fireEvent.click(await dialog.findByRole('button', allow));
    expect(await dialog.findByText('网关可读。')).toBeVisible();
    fireEvent.click(toggle);
    fireEvent.click(toggle);
    expect(await dialog.findByText('网关可读。')).toBeVisible();
    const read = { harness: 'pi', connectOnly: true };
    expect(models.mock.calls.map(([params]) => params)).toEqual([read, read, { harness: 'pi' }, read]);
  });

  it.each([false, true])('F16.10 #3455 accepts an installed Pi with unknown compatibility after failure %s', async retry => {
    const inspect = vi.fn();
    const pi = { tool: 'pi', state: 'installed', version: '0.99.0', service: 'on-demand',
      platform: 'Windows/AMD64', compatibility: 'unknown', automatic: false };
    if (retry) inspect.mockResolvedValueOnce({ ...pi, state: 'failed', version: '' });
    inspect.mockResolvedValue(pi);
    const models = vi.fn().mockResolvedValue({ models: [] });
    const { dialog, actions } = openPi(inspect, models);
    if (retry) {
      expect(await dialog.findByText(/暂时无法确认本机 Pi/)).toBeVisible();
      expect(models).not.toHaveBeenCalled();
      fireEvent.click(dialog.getByRole('button', { name: '检查连接' }));
    }
    expect(await dialog.findByText('网关可读。')).toBeVisible();
    expect(inspect).toHaveBeenCalledTimes(retry ? 2 : 1);
    expect(models).toHaveBeenCalledOnce();
    expect(models).toHaveBeenCalledWith({ harness: 'pi', connectOnly: true }, { signal: expect.any(AbortSignal) });
    fireEvent.click(dialog.getByRole('button', { name: '授权 Pi 使用此供应商' }));
    expect(actions.onOpenAdd).toHaveBeenCalledOnce();
    expect(actions.onOpenAdd).toHaveBeenCalledWith({ provider: 'example', method: 'api-key', keepExisting: true });
    expect(actions.onSubmitKey).not.toHaveBeenCalled();
  });

  it('F16.10 #3455 opens Pi installation for this provider and only lists its visible models after recheck', async () => {
    const catalog = contractCatalog('directory');
    const inspect = vi.fn().mockResolvedValueOnce({ tool: 'pi', state: 'missing', automatic: false })
      .mockResolvedValue({ tool: 'pi', state: 'installed', compatibility: 'supported', version: '1', service: 'on-demand' });
    const models = vi.fn().mockResolvedValue({ models: [
      { kind: 'model', id: 'example/one', provider: 'example', name: 'One' },
      { kind: 'model', id: 'example/two', provider: 'other', name: 'Other' },
      { kind: 'group', id: 'group/all', name: 'All' },
    ] });
    const actions = makeActions({ pi: { tools: { inspect }, models } });
    renderView(makeModel({
      catalog, providers: toProviderRows(ACCEPTED_LIST, new Set(['example']), catalog.directory),
    }), actions);
    const dialog = within(screen.getByRole('dialog', { name: 'Example API' }));
    expect(inspect).not.toHaveBeenCalled();
    fireEvent.click(dialog.getByRole('button', { name: '项目 · Pi' }));
    fireEvent.click(await dialog.findByRole('button', { name: '查看安装指引' }));
    expect(inspect).toHaveBeenCalledWith({ tool: 'pi' }, expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(models).not.toHaveBeenCalled();
    fireEvent.click(dialog.getByRole('button', { name: '检查连接' }));
    expect(await dialog.findByText('example/one')).toBeInTheDocument();
    expect(dialog.queryByText('example/two')).toBeNull();
    expect(dialog.queryByText('group/all')).toBeNull();
    expect(models).toHaveBeenCalledWith({ harness: 'pi', connectOnly: true }, expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(dialog.getByText(/未核实上游连接/)).toBeInTheDocument();
    fireEvent.click(dialog.getByRole('button', { name: '授权 Pi 使用此供应商' }));
    expect(actions.onOpenAdd).toHaveBeenCalledWith({ provider: 'example', method: 'api-key', keepExisting: true });
    expect(actions.onSubmitKey).not.toHaveBeenCalled();
  });

  it('F16.10 #3455 clears a previous Pi result when the gateway cannot be rechecked', async () => {
    const catalog = contractCatalog('directory');
    const inspect = vi.fn().mockResolvedValue({ ...installedPi, service: 'on-demand' });
    const models = vi.fn().mockResolvedValueOnce({ models: [
      { kind: 'model', id: 'example/topic', provider: 'example', name: 'Topic' },
    ], partial: true }).mockRejectedValue(new Error('PRIVATE-UPSTREAM'));
    renderView(makeModel({
      catalog, providers: toProviderRows(ACCEPTED_LIST, new Set(['example']), catalog.directory),
    }), makeActions({ pi: { tools: { inspect }, models } }));
    const dialog = within(screen.getByRole('dialog', { name: 'Example API' }));
    fireEvent.click(dialog.getByRole('button', { name: '项目 · Pi' }));
    expect(await dialog.findByText('example/topic')).toBeInTheDocument();
    expect(dialog.getByText(/目录不完整/)).toBeInTheDocument();
    fireEvent.click(dialog.getByRole('button', { name: '检查连接' }));
    expect(await dialog.findByText(/未能读取 Pi 模型目录/)).toBeInTheDocument();
    expect(dialog.queryByText('example/topic')).toBeNull();
    expect(dialog.queryByText(/PRIVATE-UPSTREAM/)).toBeNull();
  });

  it('sends one model preference draft with only the edited fields on save', () => {
    const catalog = contractCatalog('directory');
    const onUpdate = vi.fn();
    renderView(makeModel({
      catalog, providers: toProviderRows(ACCEPTED_LIST, new Set(['example']), catalog.directory),
    }), makeActions({ onUpdate }));
    const dialog = within(screen.getByRole('dialog', { name: 'Example API' }));
    fireEvent.click(dialog.getByText('模型设置'));
    fireEvent.change(dialog.getByLabelText('demo 名称'), { target: { value: 'Brief' } });
    fireEvent.change(dialog.getByLabelText('demo 最大输出'), { target: { value: '256' } });
    fireEvent.click(dialog.getByLabelText('demo 图片输入'));
    fireEvent.click(dialog.getByLabelText('demo 推理档位 low'));
    expect(dialog.getByText('推理档位 high')).toBeInTheDocument();
    expect(onUpdate).not.toHaveBeenCalled();
    fireEvent.click(dialog.getByRole('button', { name: '保存' }));
    expect(onUpdate).toHaveBeenCalledWith(expect.objectContaining({
      settings: expect.objectContaining({
        preferences: [{ id: 'demo', name: 'Brief', output: 256, images: true, efforts: ['high'] }],
      }),
    }));
  });

  it.each([
    ['mode', '这个版本的 Magpie 做不了这项修改。请更新 Magpie，或在 Magpie 里修改。'],
    ['fallback', '这个版本的 Magpie 做不了这项修改。请更新 Magpie，或在 Magpie 里修改。'],
    ['selected', '此配置仅供查看。如需修改模型，请前往 Magpie。'],
  ] as const)('offers no save and says why when the directory lacks %s', (field, text) => {
    const catalog = contractCatalog('directory');
    const row = { ...catalog.directory!.providers[0], canEditModels: false, [field]: undefined };
    const directory = { ...catalog.directory!, providers: [row] };
    renderView(makeModel({
      catalog: { ...catalog, directory }, providers: toProviderRows(ACCEPTED_LIST, new Set(['example']), directory),
    }), makeActions({ onUpdate: vi.fn() }));
    const dialog = within(screen.getByRole('dialog', { name: 'Example API' }));
    expect(dialog.getByText(text)).toBeVisible();
    expect(dialog.queryByRole('button', { name: '保存' })).toBeNull();
  });

  it('saves an ordered model draft and never removes a provider on the first click', () => {
    const catalog = contractCatalog('directory');
    const onUpdate = vi.fn();
    renderView(makeModel({
      catalog, providers: toProviderRows(ACCEPTED_LIST, new Set(['example']), catalog.directory),
    }), makeActions({ onUpdate }));
    const dialog = within(screen.getByRole('dialog', { name: 'Example API' }));
    fireEvent.click(dialog.getByText('模型设置'));
    fireEvent.change(dialog.getByLabelText('demo 上下文窗口'), { target: { value: '16384' } });
    fireEvent.click(dialog.getByRole('button', { name: '供应商列表' }));
    fireEvent.click(dialog.getByText('高级'));
    fireEvent.click(dialog.getByRole('button', { name: '移除回退 group/work' }));
    expect(onUpdate).not.toHaveBeenCalled();
    fireEvent.click(dialog.getByRole('button', { name: '保存' }));
    expect(onUpdate).toHaveBeenCalledWith({
      action: 'save', provider: 'example', expectedRevision: catalog.directory!.providers[0].revision,
      settings: { mode: 'all', models: [], fallback: [], unlisted: false, windows: [{ id: 'demo', tokens: 16384 }] },
    });
    fireEvent.click(dialog.getByRole('button', { name: '移除供应商' }));
    expect(onUpdate).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole('button', { name: '确认移除' }));
    expect(onUpdate).toHaveBeenLastCalledWith({
      action: 'remove', provider: 'example', expectedRevision: catalog.directory!.providers[0].revision, confirm: true,
    });
  });

  it('keeps best-in-family picks when only fallback order changes', () => {
    const catalog = contractCatalog('directory');
    const selected = ['demo', 'another'];
    const row = {
      ...catalog.directory!.providers[0], mode: 'best' as const, selected,
      fallback: ['example/demo', 'group/work'],
    };
    const directory = { ...catalog.directory!, providers: [row] };
    const onUpdate = vi.fn();
    renderView(makeModel({
      catalog: { ...catalog, directory }, providers: toProviderRows(ACCEPTED_LIST, new Set(['example']), directory),
    }), makeActions({ onUpdate }));
    const dialog = within(screen.getByRole('dialog', { name: 'Example API' }));
    fireEvent.click(dialog.getByText('高级'));
    fireEvent.click(dialog.getByRole('button', { name: '上移 group/work' }));
    fireEvent.click(dialog.getByRole('button', { name: '保存' }));
    expect(onUpdate).toHaveBeenCalledExactlyOnceWith({
      action: 'save', provider: 'example', expectedRevision: row.revision,
      settings: { mode: 'best', models: selected, unlisted: false, fallback: ['group/work', 'example/demo'] },
    });
  });

  it('keeps selection across equivalent renders and clears it when the directory changes', () => {
    const actions = makeActions();
    const catalog = { ...ACCEPTED_CATALOG, directory: { providers: [], presets: [] } };
    const rows = () => toProviderRows([...ACCEPTED_LIST, MANAGED_ROW], new Set());
    const view = renderView(makeModel({ catalog, providers: rows() }), actions);
    fireEvent.click(screen.getByRole('button', { name: '选择' }));
    fireEvent.click(screen.getByRole('checkbox', { name: '选择 example' }));
    view.update(makeModel({ catalog, providers: rows() }), actions);
    expect(screen.getByRole('checkbox', { name: '选择 example' })).toBeChecked();
    view.update(makeModel({ catalog: { ...catalog, directory: { ...catalog.directory } }, providers: rows() }), actions);
    expect(screen.queryByRole('checkbox', { name: '选择 example' })).toBeNull();
  });

  it('opens searchable grouped catalog tiles from one Add button, supports keyboard nav and preserves query on Back', async () => {
    const actions = makeActions();
    const view = renderView(makeModel(), actions);

    expect(screen.queryByRole('button', { name: '选择服务商' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '添加' }));
    const dialog = await screen.findByRole('dialog', { name: '选择模型服务商' });
    const search = within(dialog).getByRole('searchbox', { name: '搜索服务商' });
    expect(document.activeElement).toBe(search);
    expect(within(dialog).queryByRole('button', { name: '读取预设目录' })).toBeNull();

    fireEvent.change(search, { target: { value: 'sub' } });
    const subTile = within(dialog).getByRole('button', { name: /Example Subscription/ });
    expect(within(dialog).queryByRole('button', { name: /Example API/ })).toBeNull();
    fireEvent.keyDown(search, { key: 'ArrowDown' });
    expect(document.activeElement).toBe(subTile);
    fireEvent.keyDown(subTile, { key: 'ArrowUp' });
    expect(document.activeElement).toBe(search);

    fireEvent.change(search, { target: { value: 'example' } });
    fireEvent.click(within(dialog).getByRole('button', { name: /Example API/ }));
    expect(actions.onOpenAdd).toHaveBeenCalledWith({ provider: 'example', method: 'api-key', keepExisting: true });

    view.update(
      makeModel({
        dialog: {
          kind: 'add',
          provider: 'example',
          method: 'api-key',
          pinned: true,
          keyMode: 'append',
          busy: false,
          error: null,
          canImportKey: true,
          canLogin: true,
        },
      }),
      actions,
    );
    const addDialog = await screen.findByRole('dialog', { name: '添加 provider' });
    const keyInput = within(addDialog).getByLabelText('Key') as HTMLInputElement;
    fireEvent.change(keyInput, { target: { value: 'sk-clear-on-back' } });
    fireEvent.click(within(addDialog).getByRole('button', { name: '返回' }));
    expect(keyInput.value).toBe('');
    expect(actions.onCloseDialog).toHaveBeenCalledTimes(1);

    view.update(makeModel({ dialog: null }), actions);
    const reopened = await screen.findByRole('dialog', { name: '选择模型服务商' });
    expect(within(reopened).getByRole('searchbox', { name: '搜索服务商' })).toHaveValue('example');
    expect(document.body.innerHTML).not.toContain('sk-clear-on-back');
  });

  it('uses new:true for unconfigured presets, omits new for subscriptions and keeps manual fallback on empty catalog', async () => {
    const actions = makeActions();
    const view = renderView(makeModel({ providers: [] }), actions);

    fireEvent.click(screen.getByRole('button', { name: '添加' }));
    const dialog = await screen.findByRole('dialog', { name: '选择模型服务商' });
    fireEvent.click(within(dialog).getByRole('button', { name: /Example API/ }));
    expect(actions.onOpenAdd).toHaveBeenCalledWith({ provider: 'example', method: 'api-key', new: true });

    fireEvent.click(screen.getByRole('button', { name: '添加' }));
    fireEvent.click(within(await screen.findByRole('dialog', { name: '选择模型服务商' })).getByRole('button', { name: /Example Subscription/ }));
    expect(actions.onOpenAdd).toHaveBeenLastCalledWith({ provider: 'example-sub', method: 'subscription' });

    view.update(makeModel({ catalog: EMPTY_CATALOG, providers: [] }), actions);
    fireEvent.click(screen.getByRole('button', { name: '添加' }));
    const emptyDialog = await screen.findByRole('dialog', { name: '选择模型服务商' });
    fireEvent.click(within(within(emptyDialog).getByRole('region', { name: 'API Key' })).getByRole('button', { name: /手动输入服务商名/ }));
    expect(actions.onOpenAdd).toHaveBeenLastCalledWith({ provider: '', method: 'api-key' });
  });
});

describe('switches, capabilities and catalog states', () => {
  it('dispatches provider and key switches without optimistic mutation and never switches accounts', () => {
    const onSetEnabled = vi.fn<(target: UserProviderSetEnabledParams) => void>();
    const model = makeModel({
      providers: toProviderRows([...ACCEPTED_LIST, SUB_ROW], new Set(['example', SUB_ROW.provider])),
    });
    renderWithNotifications(<ProviderKeysView model={model} actions={makeActions({ onSetEnabled })} />);

    const providerSwitch = screen.getByRole('switch', { name: '切换 example 启用状态' });
    fireEvent.click(providerSwitch);
    expect(onSetEnabled).toHaveBeenCalledWith({ provider: 'example', scope: 'provider', enabled: false });
    expect('keyId' in (onSetEnabled.mock.calls[0]?.[0] ?? {})).toBe(false);
    expect(providerSwitch).toHaveAttribute('aria-checked', 'true');

    const keySwitch = screen.getByRole('switch', { name: '切换 example Key sample-key-id 启用状态' });
    fireEvent.click(keySwitch);
    expect(onSetEnabled).toHaveBeenLastCalledWith(
      { provider: 'example', scope: 'key', keyId: 'sample-key-id', enabled: false }, 'sample-key-id',
    );
    expect(keySwitch).toHaveAttribute('aria-checked', 'true');

    fireEvent.click(screen.getByRole('switch', { name: `切换 ${SUB_ROW.provider} 账号登录 acct-1 启用状态` }));
    expect(onSetEnabled).toHaveBeenCalledTimes(2);
    expectUnavailableToast('切换 账号登录 状态暂不可用。');
  });

  it('disables refused switches until a refreshed catalog permits them and never asks for a Magpie version', () => {
    const actions = makeActions();
    const providers = toProviderRows(ACCEPTED_LIST, new Set(['example']));
    const capabilities = ACCEPTED_CATALOG.capabilities.map(cap => ({
      ...cap, canSetEnabled: false, keys: cap.keys.map(key => ({ ...key, canSetEnabled: false })),
    }));
    const view = renderView(makeModel({ providers, catalog: { ...ACCEPTED_CATALOG, capabilities } }), actions);
    const provider = screen.getByRole('switch', { name: '切换 example 启用状态' });
    const key = screen.getByRole('switch', { name: '切换 example Key sample-key-id 启用状态' });
    expect(provider).toBeDisabled();
    expect(key).toBeDisabled();
    expect(screen.queryByText(/升级|0\.1\.\d+/)).toBeNull();
    fireEvent.click(provider);
    fireEvent.click(key);
    expect(actions.onSetEnabled).not.toHaveBeenCalled();
    view.update(makeModel({ providers }), actions);
    expect(provider).toBeEnabled();
    expect(key).toBeEnabled();
    fireEvent.click(provider);
    expect(actions.onSetEnabled).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['missing switch state', true, false, '状态未知'],
    ['disabled', true, true, '已停用'],
    ['protected and disabled', false, false, '已停用'],
  ] as const)('labels a provider with %s from its own capabilities', (_, canImportKey, canSetEnabled, status) => {
    const catalog = contractCatalog('directory');
    const entry = { ...(canImportKey ? ACCEPTED_LIST[0]! : MANAGED_ROW), enabled: false };
    const source = catalog.directory!.providers[0]!;
    const directory = { ...catalog.directory!, providers: [{ ...source, provider: entry.provider, name: entry.provider }] };
    const capability = catalog.capabilities.find((cap) => cap.provider === entry.provider)!;
    const capabilities = [{ ...capability, canImportKey, canSetEnabled }];
    const providers = toProviderRows([entry], new Set(), directory);
    renderView(makeModel({ catalog: { ...catalog, directory, capabilities }, providers }), makeActions());

    fireEvent.change(screen.getByRole('searchbox', { name: '搜索已配置的服务商' }), {
      target: { value: entry.provider },
    });
    const heading = screen.getByRole('button', { name: new RegExp(entry.provider) });
    expect(within(heading).getByText(status, { exact: true })).toBeVisible();
    expect(within(heading).queryByText(status === '状态未知' ? '已停用' : '状态未知', { exact: true })).toBeNull();
    const toggle = screen.getByRole('switch', { name: `切换 ${entry.provider} 启用状态` });
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    if (canSetEnabled) expect(toggle).toBeEnabled();
    else expect(toggle).toBeDisabled();
  });

  it('labels an unswitchable Key with missing state as unknown and keeps its switch off', () => {
    const entry = ACCEPTED_LIST[0]!;
    const keyId = entry.keys[0]!.keyId;
    const provider = { ...entry, keys: [{ keyId, enabled: false }] };
    const capabilities = ACCEPTED_CATALOG.capabilities.map((cap) => cap.provider !== entry.provider ? cap : {
      ...cap, keys: cap.keys.map((key) => key.keyId !== keyId ? key : { ...key, canSetEnabled: false }),
    });
    renderView(makeModel({
      providers: toProviderRows([provider], new Set([entry.provider])),
      catalog: { ...ACCEPTED_CATALOG, capabilities },
    }), makeActions());

    const toggle = screen.getByRole('switch', { name: `切换 ${entry.provider} Key ${keyId} 启用状态` });
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    expect(toggle).toBeDisabled();
    const row = within(toggle.closest('li')!);
    expect(row.getByText('状态未知', { exact: true })).toBeVisible();
    expect(row.queryByText('已停用', { exact: true })).toBeNull();
  });

  it('enforces managed/restricted capabilities and fails closed for rows absent from capabilities', () => {
    const actions = makeActions();
    const model = makeModel({
      providers: toProviderRows([...ACCEPTED_LIST, MANAGED_ROW, SUB_ROW], new Set(['example', MANAGED_ROW.provider, SUB_ROW.provider])),
    });
    renderWithNotifications(<ProviderKeysView model={model} actions={actions} />);

    const exampleRow = document.getElementById('provider-example-credentials')!.closest('li')!;
    fireEvent.click(within(exampleRow).getByRole('button', { name: '再登录一个账号' }));
    expectUnavailableToast('账号登录暂不可用。');
    expect(actions.onOpenAdd).not.toHaveBeenCalled();
    dismissToasts();

    const managedRow = document.getElementById(`provider-${MANAGED_ROW.provider}-credentials`)!.closest('li')!;
    expect(within(managedRow).getByRole('switch', { name: `切换 ${MANAGED_ROW.provider} 启用状态` })).toBeDisabled();
    expect(screen.queryByText(/0\.1\.7042/)).toBeNull();
    fireEvent.click(within(managedRow).getByRole('button', { name: '再添加一把 Key' }));
    expectUnavailableToast('添加 Key暂不可用。');
    dismissToasts();
    expect(within(managedRow).getByRole('switch', { name: `切换 ${MANAGED_ROW.provider} Key ${MANAGED_CAP.keys[0]!.keyId} 启用状态` })).toBeDisabled();
    fireEvent.click(within(managedRow).getByRole('button', { name: `Key ${MANAGED_CAP.keys[0]!.keyId} 操作菜单` }));
    fireEvent.click(within(screen.getByRole('menu', { name: `Key ${MANAGED_CAP.keys[0]!.keyId} 操作菜单` })).getByRole('menuitem', { name: '删除 Key' }));
    expectUnavailableToast('删除账号或 Key暂不可用。');
    dismissToasts();

    const unlistedRow = document.getElementById(`provider-${SUB_ROW.provider}-credentials`)!.closest('li')!;
    fireEvent.click(within(unlistedRow).getByRole('switch', { name: `切换 ${SUB_ROW.provider} 启用状态` }));
    expectUnavailableToast(`切换 ${SUB_ROW.provider} 状态暂不可用。`);
    dismissToasts();
    fireEvent.click(within(unlistedRow).getByRole('button', { name: '再添加一把 Key' }));
    expectUnavailableToast('添加 Key暂不可用。');

    expect(actions.onSetEnabled).not.toHaveBeenCalled();
    expect(actions.onOpenAdd).not.toHaveBeenCalled();
    expect(actions.onAskRemove).not.toHaveBeenCalled();
  });

  it('denies target mutations and credential collection on catalog:null until refresh while keeping catalog:undefined legacy usable', () => {
    const actions = makeActions();
    const expanded = toProviderRows(ACCEPTED_LIST, new Set(['example']));
    const view = renderView(makeModel({ catalog: null, providers: expanded }), actions);

    expect(screen.queryByRole('button', { name: '选择服务商' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '添加' }));
    expectUnavailableToast('添加本机模型账号暂不可用。');
    expect(screen.queryByRole('dialog')).toBeNull();
    dismissToasts();

    fireEvent.click(screen.getByRole('switch', { name: '切换 example 启用状态' }));
    expectUnavailableToast('切换 example 状态暂不可用。');
    dismissToasts();

    fireEvent.click(screen.getByRole('button', { name: '再添加一把 Key' }));
    expectUnavailableToast('添加 Key暂不可用。');
    dismissToasts();

    fireEvent.click(screen.getByRole('button', { name: '再登录一个账号' }));
    expectUnavailableToast('账号登录暂不可用。');
    dismissToasts();

    fireEvent.click(screen.getByRole('button', { name: 'Key sample-key-id 操作菜单' }));
    fireEvent.click(within(screen.getByRole('menu', { name: 'Key sample-key-id 操作菜单' })).getByRole('menuitem', { name: '删除 Key' }));
    expectUnavailableToast('删除账号或 Key暂不可用。');
    dismissToasts();

    expect(actions.onOpenAdd).not.toHaveBeenCalled();
    expect(actions.onAskRemove).not.toHaveBeenCalled();
    expect(actions.onSetEnabled).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '刷新' })).toBeEnabled();

    view.update(makeModel({ catalog: undefined, providers: expanded }), actions);
    expect(screen.getByRole('button', { name: '选择服务商' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '添加' }));
    expect(actions.onOpenAdd).toHaveBeenCalledWith();
    fireEvent.click(screen.getByRole('switch', { name: '切换 example 启用状态' }));
    expectUnavailableToast('切换 example 状态暂不可用。');
    expect(actions.onSetEnabled).not.toHaveBeenCalled();
  });

  it('blocks dispatch when onSetEnabled is missing, switchBusy is true, or list is stale', () => {
    const onSetEnabled = vi.fn();
    const expanded = toProviderRows(ACCEPTED_LIST, new Set(['example']));
    const view = renderView(makeModel({ providers: expanded }), makeActions({ onSetEnabled: undefined }));

    fireEvent.click(screen.getByRole('switch', { name: '切换 example 启用状态' }));
    expectUnavailableToast('切换 example 状态暂不可用。');
    dismissToasts();

    view.update(makeModel({ switchBusy: true, providers: expanded }), makeActions({ onSetEnabled }));
    expect(screen.getByRole('switch', { name: '切换 example 启用状态' })).toBeDisabled();
    expect(screen.getByRole('switch', { name: '切换 example Key sample-key-id 启用状态' })).toBeDisabled();

    view.update(makeModel({ gateway: 'read-failed', writable: false, providers: [] }), makeActions({ onSetEnabled }));
    expect(screen.getByText(/当前显示上次读取结果/)).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: '切换 example 启用状态' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    expect(onSetEnabled).not.toHaveBeenCalled();
  });
});

describe('catalog layout regression guards', () => {
  it('shows just the labeled clear action in the directory and chooser searches', async () => {
    renderView(makeModel(), makeActions());
    const directory = screen.getByRole('searchbox', { name: '搜索已配置的服务商' });
    fireEvent.change(directory, { target: { value: 'example' } });
    fireEvent.click(screen.getByRole('button', { name: '清空搜索' }));
    expect(directory).toHaveValue('');

    fireEvent.click(screen.getByRole('button', { name: '添加' }));
    const chooser = within(await screen.findByRole('dialog', { name: '选择模型服务商' }));
    const search = chooser.getByRole('searchbox', { name: '搜索服务商' });
    fireEvent.change(search, { target: { value: 'Example API' } });
    fireEvent.click(chooser.getByRole('button', { name: '清空服务商搜索' }));
    expect(search).toHaveValue('');

    const css = readFileSync(resolve(GUI_ROOT, 'src/features/model/impl/views/model-providers.css'), 'utf8');
    for (const selector of ['.model-providers__search-input', '.model-choice__search']) {
      const rule = css.split(selector + '::-webkit-search-cancel-button')[1]?.split('}')[0];
      expect(rule ?? '', selector).toMatch(/display:\s*none;/);
    }
  });

  it('enforces scrollable sheet, responsive grid, wrapping and focus styles in model-providers.css', () => {
    const css = readFileSync(resolve(GUI_ROOT, 'src/features/model/impl/views/model-providers.css'), 'utf8');
    const scroll = css.match(/\.model-choice__scroll\s*\{([^}]*)\}/s)?.[1] ?? '';
    expect(scroll).toContain('overflow-y: auto;');
    expect(css).toMatch(/\.model-choice__grid > :only-child\s*\{[^}]*grid-column:\s*1\s*\/\s*-1;/s);
    expect(scroll).toContain('min-height: 0;');
    expect(css).toMatch(/\.model-choice__search:focus-visible\s*\{[^}]*outline-offset:\s*calc\(-1 \* var\(--ui-focus-width\)\);/s);
    expect(css).toMatch(/\.model-choice__grid\s*\{[^}]*grid-template-columns:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\);/s);
    expect(css).toMatch(/\.model-choice-tile\s+\.ui-list-row__title[\s\S]*overflow-wrap:\s*anywhere;/);
    expect(css).toMatch(/\.model-choice-tile:focus-visible\s*\{[^}]*outline:\s*var\(--ui-focus-width\)\s+solid\s+var\(--ui-focus\);/s);
    const mobile = css.match(/@media\s*\(max-width:\s*640px\)\s*\{([\s\S]*?)\n\}/)?.[1] ?? '';
    expect(mobile).toMatch(/\.model-choice__grid\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\);/s);
  });
});
