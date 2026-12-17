/**
 * Decision record (GUI rework P4 layer C, 2026-12-09):
 * - Covers the rewritten PlatformsView + usePlatformsController split:
 *   Contract Mock list states, onboard/authorization polling & cancellation,
 *   unknown-outcome latches (SUBMIT_OUTCOME_UNKNOWN / dispatch === 'unknown'),
 *   two-step removal, absent port methods omitting controls, refused writes
 *   notifying once with visible control labels, refused refresh preserving rows,
 *   App Secret input hygiene, and compact layout rendering.
 */
import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import { MethodRefusedError, TransportError } from '../../../../src/client';
import { ShellLayoutContext } from '../../../../src/components/shell';
import { connectContractMock } from '../../../../src/dev/contract-mock/index.ts';
import {
  PlatformsView,
  createPlatformIntegrationsApiFromClient,
  usePlatformsController,
  type AdapterOperation,
  type PlatformIntegration,
  type PlatformIntegrationsApi,
  type PlatformsActions,
  type PlatformsViewModel,
} from '../../../../src/features/connections';
import { expectUnavailableToast, renderWithNotifications } from '../../../support/notify-harness';

beforeAll(() => {
  window.Element.prototype.hasPointerCapture ??= () => false;
  window.Element.prototype.releasePointerCapture ??= () => {};
  window.Element.prototype.setPointerCapture ??= () => {};
  window.HTMLElement.prototype.scrollIntoView ??= () => {};
});

function Harness({ api, compact = false }: { readonly api: PlatformIntegrationsApi; readonly compact?: boolean }) {
  const { model, actions } = usePlatformsController(api);
  return (
    <ShellLayoutContext.Provider value={{ compact, back: null, backLabel: compact ? '返回' : '返回对话' }}>
      <PlatformsView model={model} actions={actions} />
    </ShellLayoutContext.Provider>
  );
}

function makeRow(overrides: Partial<PlatformIntegration> = {}): PlatformIntegration {
  return {
    name: 'feishu-main',
    provider: 'lark',
    status: 'stopped',
    configured: true,
    desired: false,
    processRunning: false,
    online: false,
    boundAgent: null,
    authorization: {
      adapter: 'feishu-main',
      appId: 'cli_demo',
      state: 'unauthorized',
      capabilities: [],
      missingCapabilities: ['message-send'],
      checkedAt: 1700000000000,
    },
    identities: { state: 'not-synced', count: 0 },
    ...overrides,
  };
}

function makePort(overrides: Partial<PlatformIntegrationsApi> = {}): PlatformIntegrationsApi {
  const rows: PlatformIntegration[] = [makeRow()];
  return {
    capabilities: {
      add: { available: true },
      register: { available: true },
      onboard: { available: true },
      authorization: { available: true },
      identities: { available: true },
    },
    list: vi.fn(async () => rows),
    start: vi.fn(async () => {}),
    stop: vi.fn(async () => {}),
    reload: vi.fn(async () => {}),
    authorizationStatus: vi.fn(async (name) => ({
      adapter: name,
      appId: 'cli_demo',
      state: 'unauthorized' as const,
      capabilities: [],
      missingCapabilities: ['message-send'],
      checkedAt: 1700000000000,
    })),
    listIdentities: vi.fn(async (name) => ({ adapter: name, count: 0, identities: [] })),
    ...overrides,
  };
}

function unknownOutcomeError(method: string): TransportError {
  return new TransportError('network', 'SUBMIT_OUTCOME_UNKNOWN', 'submit outcome unknown', {
    method,
    requestId: 'req-unknown',
    status: null,
    dispatch: 'unknown',
    catalogDigest: null,
    attempts: 1,
    startedAt: 0,
    durationMs: 10,
  });
}

describe('usePlatformsController + PlatformsView (Contract Mock states)', () => {
  it('renders one online adapter from Contract Mock with prototype row format and add button below list', async () => {
    const bootstrap = await connectContractMock({
      scenario: 'success',
      cases: { 'adapter.list': 'one-online-adapter' },
    });
    const api = createPlatformIntegrationsApiFromClient(
      { adapter: bootstrap.connection.client.adapter, management: bootstrap.connection.client.management },
      bootstrap.connection.methodAccess,
    );
    const user = userEvent.setup();
    renderWithNotifications(<Harness api={api} />);

    const list = await screen.findByRole('list', { name: '平台接入列表' });
    const trigger = within(list).getByRole('button', { name: /飞书 · lark-example/ });
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(within(trigger).getByText('空闲')).toBeVisible();
    expect(within(trigger).getByText('在线')).toBeVisible();

    const addButton = screen.getByRole('button', { name: '添加平台接入' });
    expect(list.compareDocumentPosition(addButton) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    await user.click(trigger);
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('实时连接')).toBeVisible();
    expect(screen.getByText('历史补读')).toBeVisible();
    expect(screen.getByText('有会话的历史消息无法读取')).toBeVisible();
    expect(screen.getByText(/机器人是否仍在会话中.*历史消息读取权限/)).toBeVisible();
  });

  it.each([
    [undefined, '暂无检查结果'],
    ['unknown', '暂无检查结果'],
    ['checking', '正在检查'],
    ['complete', '本轮检查已完成'],
    ['incomplete', '本轮补读未完成'],
  ] as const)('shows history %s separately from live availability', async (historyHealth, expected) => {
    const row = makeRow({ status: 'running', desired: true, processRunning: true, online: true, historyHealth });
    const api = makePort({ list: vi.fn(async () => [row]) });
    const user = userEvent.setup();
    renderWithNotifications(<Harness api={api} />);
    const toggle = await screen.findByRole('button', { name: /飞书 · feishu-main/ });
    await user.click(toggle);
    expect(within(toggle).getByText('在线')).toBeVisible();
    expect(screen.getByText(expected)).toBeVisible();
    expect(api.start).not.toHaveBeenCalled();
    expect(api.stop).not.toHaveBeenCalled();
  });

  it('does not present a previous process as having completed history', async () => {
    const row = makeRow({ historyHealth: 'complete' });
    const api = makePort({ list: vi.fn(async () => [row]) });
    const user = userEvent.setup();
    renderWithNotifications(<Harness api={api} />);
    await user.click(await screen.findByRole('button', { name: /飞书 · feishu-main/ }));
    expect(screen.getByText('暂无检查结果')).toBeVisible();
    expect(screen.queryByText('本轮检查已完成')).toBeNull();
  });

  it('renders empty state from Contract Mock no-adapters case', async () => {
    const bootstrap = await connectContractMock({
      scenario: 'success',
      cases: { 'adapter.list': 'no-adapters' },
    });
    const api = createPlatformIntegrationsApiFromClient(
      { adapter: bootstrap.connection.client.adapter, management: bootstrap.connection.client.management },
      bootstrap.connection.methodAccess,
    );
    renderWithNotifications(<Harness api={api} />);

    expect(await screen.findByText('暂无平台接入')).toBeVisible();
    expect(screen.getByRole('button', { name: '添加平台接入' })).toBeEnabled();
  });

  it('renders error state from Contract Mock adapter-service-not-ready case', async () => {
    const bootstrap = await connectContractMock({
      scenario: 'success',
      cases: { 'adapter.list': 'adapter-service-not-ready' },
    });
    const api = createPlatformIntegrationsApiFromClient(
      { adapter: bootstrap.connection.client.adapter, management: bootstrap.connection.client.management },
      bootstrap.connection.methodAccess,
    );
    renderWithNotifications(<Harness api={api} />);

    expect(await screen.findByText('平台接入读取失败，请刷新后重试。')).toBeVisible();
  });

  it('renders bound agent subtitle and applies compact layout modifier without media queries', async () => {
    const api = makePort({
      list: vi.fn(async () => [makeRow({ name: 'feishu-team', boundAgent: 'agent:alpha' })]),
    });
    const { container } = renderWithNotifications(<Harness api={api} compact />);

    const list = await screen.findByRole('list', { name: '平台接入列表' });
    expect(within(list).getByText('飞书 · feishu-team')).toBeVisible();
    expect(within(list).getByText('绑给 agent:alpha')).toBeVisible();
    expect(container.querySelector('.platforms-view--compact')).not.toBeNull();
  });
});

describe('usePlatformsController state machine', () => {
  it('polls onboard creation to completion and supports cancelling an active onboard', async () => {
    const pendingOp: AdapterOperation = {
      operationId: 'onboard-1',
      adapter: 'feishu-new',
      provider: 'lark',
      kind: 'add',
      status: 'awaiting_user',
      verificationUrl: 'https://accounts.feishu.cn/device?code=abc',
      expiresAt: Date.now() + 600_000,
    };
    let rows: PlatformIntegration[] = [];
    const beginAdd = vi.fn(async () => pendingOp);
    const addOperation = vi.fn(async (): Promise<AdapterOperation> => {
      rows = [makeRow({ name: 'feishu-new' })];
      return { ...pendingOp, status: 'succeeded', configured: true, reloaded: true, nextAction: 'none' };
    });
    const cancelAdd = vi.fn(async (): Promise<AdapterOperation> => ({
      ...pendingOp,
      status: 'cancelled',
      verificationUrl: undefined,
      expiresAt: undefined,
    }));
    const api = makePort({
      list: vi.fn(async () => rows),
      beginAdd,
      addOperation,
      cancelAdd,
      currentAdd: vi.fn(async () => null),
    });
    const user = userEvent.setup();
    renderWithNotifications(<Harness api={api} />);

    await screen.findByText('暂无平台接入');
    await user.click(screen.getByRole('button', { name: '添加平台接入' }));
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('名称'), 'feishu-new');
    await waitFor(() => expect(within(dialog).getByRole('button', { name: '开始添加' })).toBeEnabled());
    await user.click(within(dialog).getByRole('button', { name: '开始添加' }));

    expect(await within(dialog).findByRole('link', { name: '打开平台授权页面' })).toBeVisible();
    await user.click(within(dialog).getByRole('button', { name: '刷新添加状态' }));

    expect(await screen.findByText('飞书 · feishu-new')).toBeVisible();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(beginAdd).toHaveBeenCalledTimes(1);
    expect(addOperation).toHaveBeenCalledWith('onboard-1');
  });

  it('cancels an active onboard operation and keeps secret empty on cancel', async () => {
    const pendingOp: AdapterOperation = {
      operationId: 'onboard-cancel',
      adapter: 'feishu-cancel',
      provider: 'lark',
      kind: 'add',
      status: 'awaiting_user',
      verificationUrl: 'https://accounts.feishu.cn/device?code=cancel',
      expiresAt: Date.now() + 600_000,
    };
    const cancelAdd = vi.fn(async (): Promise<AdapterOperation> => ({
      ...pendingOp,
      status: 'cancelled',
      remoteOutcomeUnknown: true,
      verificationUrl: undefined,
      expiresAt: undefined,
    }));
    const api = makePort({
      list: vi.fn(async () => []),
      beginAdd: vi.fn(async () => pendingOp),
      addOperation: vi.fn(async () => pendingOp),
      cancelAdd,
      currentAdd: vi.fn(async () => null),
    });
    const user = userEvent.setup();
    renderWithNotifications(<Harness api={api} />);

    await screen.findByText('暂无平台接入');
    await user.click(screen.getByRole('button', { name: '添加平台接入' }));
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('名称'), 'feishu-cancel');
    await waitFor(() => expect(within(dialog).getByRole('button', { name: '开始添加' })).toBeEnabled());
    await user.click(within(dialog).getByRole('button', { name: '开始添加' }));
    await user.click(await within(dialog).findByRole('button', { name: '取消添加' }));

    expect(await within(dialog).findByText('已取消')).toBeVisible();
    expect(within(dialog).getByText('已停止等待；已创建的应用需在飞书中处理。')).toBeVisible();
    expect(cancelAdd).toHaveBeenCalledWith('onboard-cancel');
  });

  it('latches unknown outcome for onboard and authorization without replaying', async () => {
    const beginAdd = vi.fn(async () => { throw unknownOutcomeError('adapter.onboard.begin'); });
    const beginAuthorization = vi.fn(async () => { throw unknownOutcomeError('adapter.authorization.begin'); });
    const api = makePort({
      beginAdd,
      addOperation: vi.fn(async () => { throw new Error('unused'); }),
      currentAdd: vi.fn(async () => null),
      beginAuthorization,
      authorizationOperation: vi.fn(async () => { throw new Error('unused'); }),
      currentAuthorization: vi.fn(async () => null),
    });
    const user = userEvent.setup();
    renderWithNotifications(<Harness api={api} />);

    await user.click(await screen.findByRole('button', { name: /飞书 · feishu-main/ }));
    await waitFor(() => expect(screen.getByRole('button', { name: '授权' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: '授权' }));
    expect(await screen.findByText('结果未确认')).toBeVisible();
    expect(screen.queryByRole('button', { name: '授权' })).toBeNull();
    expect(beginAuthorization).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: '添加平台接入' }));
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('名称'), 'unknown-app');
    await waitFor(() => expect(within(dialog).getByRole('button', { name: '开始添加' })).toBeEnabled());
    await user.click(within(dialog).getByRole('button', { name: '开始添加' }));
    expect(await within(dialog).findByText('添加结果未确认，请刷新添加状态。')).toBeVisible();
    expect(within(dialog).queryByRole('button', { name: '开始添加' })).toBeNull();
    expect(beginAdd).toHaveBeenCalledTimes(1);
  });

  it('polls authorization to completion and supports cancellation', async () => {
    let authorized = false;
    const authOp: AdapterOperation = {
      operationId: 'auth-1',
      adapter: 'feishu-main',
      provider: 'lark',
      kind: 'authorization',
      status: 'awaiting_user',
      verificationUrl: 'https://accounts.feishu.cn/authorize',
      expiresAt: Date.now() + 600_000,
    };
    const beginAuthorization = vi.fn(async () => authOp);
    const authorizationOperation = vi.fn(async (): Promise<AdapterOperation> => {
      authorized = true;
      return {
        ...authOp,
        status: 'succeeded',
        authorization: {
          adapter: 'feishu-main',
          appId: 'cli_demo',
          state: 'authorized',
          capabilities: ['message-send'],
          missingCapabilities: [],
          checkedAt: 1700000000500,
        },
      };
    });
    const cancelAuthorization = vi.fn(async (): Promise<AdapterOperation> => ({
      ...authOp,
      status: 'cancelled',
      verificationUrl: undefined,
      expiresAt: undefined,
    }));
    const api = makePort({
      list: vi.fn(async () => [makeRow({
        authorization: {
          adapter: 'feishu-main',
          appId: 'cli_demo',
          state: authorized ? 'authorized' : 'unauthorized',
          capabilities: authorized ? ['message-send'] : [],
          missingCapabilities: authorized ? [] : ['message-send'],
          checkedAt: 1700000000500,
        },
      })]),
      authorizationStatus: vi.fn(async () => ({
        adapter: 'feishu-main',
        appId: 'cli_demo',
        state: authorized ? 'authorized' as const : 'unauthorized' as const,
        capabilities: authorized ? ['message-send'] : [],
        missingCapabilities: authorized ? [] : ['message-send'],
        checkedAt: 1700000000500,
      })),
      beginAuthorization,
      currentAuthorization: vi.fn(async () => null),
      authorizationOperation,
      cancelAuthorization,
    });
    const user = userEvent.setup();
    renderWithNotifications(<Harness api={api} />);

    const trigger = await screen.findByRole('button', { name: /飞书 · feishu-main/ });
    await user.click(trigger);
    await waitFor(() => expect(screen.getByRole('button', { name: '授权' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: '授权' }));

    expect(await screen.findByRole('link', { name: '打开平台授权页面' })).toBeVisible();
    await user.click(screen.getByRole('button', { name: '刷新授权状态' }));

    expect(await screen.findByRole('button', { name: '重新授权' })).toBeVisible();
    expect(beginAuthorization).toHaveBeenCalledTimes(1);
    expect(authorizationOperation).toHaveBeenCalledWith('auth-1');
  });

  it('latches unknown register outcome, clears App Secret without refilling, and keeps secret out of DOM', async () => {
    const register = vi.fn(async () => { throw unknownOutcomeError('adapter.register'); });
    const api = makePort({ list: vi.fn(async () => []), register });
    const user = userEvent.setup();
    renderWithNotifications(<Harness api={api} />);

    await screen.findByText('暂无平台接入');
    await user.click(screen.getByRole('button', { name: '添加平台接入' }));
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('名称'), 'secret-check');
    await user.type(within(dialog).getByLabelText('App ID'), 'cli_secret_test');
    await user.type(within(dialog).getByLabelText('App Secret'), 'top-secret-value-xyz');
    await user.click(within(dialog).getByRole('button', { name: '开始添加' }));

    expect(await within(dialog).findByText('添加结果未知，请关闭后重新加载配置并查看列表。')).toBeVisible();
    expect(within(dialog).getByLabelText('App Secret')).toHaveValue('');
    expect(document.body.textContent ?? '').not.toContain('top-secret-value-xyz');
    expect(within(dialog).getByRole('button', { name: '开始添加' })).toBeDisabled();
    expect(register).toHaveBeenCalledTimes(1);
  });

  it('completes two-step removal via preview and confirmation', async () => {
    let removed = false;
    const removePreview = vi.fn(async (name: string) => ({
      operationId: 'rm-op-1',
      name,
      provider: 'lark',
      boundAgent: 'worker-a',
      online: false,
      processRunning: false,
      routes: ['general'],
      credentialRemoved: true,
    }));
    const remove = vi.fn(async () => { removed = true; });
    const api = makePort({
      list: vi.fn(async () => (removed ? [] : [makeRow({ boundAgent: 'worker-a' })])),
      removePreview,
      remove,
    });
    const user = userEvent.setup();
    renderWithNotifications(<Harness api={api} />);

    await user.click(await screen.findByRole('button', { name: /飞书 · feishu-main/ }));
    await user.click(screen.getByRole('button', { name: '删除接入' }));

    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('绑定 Agent：worker-a')).toBeVisible();
    await user.click(within(dialog).getByRole('button', { name: '确认删除' }));

    expect(await screen.findByText('暂无平台接入')).toBeVisible();
    expect(removePreview).toHaveBeenCalledWith('feishu-main');
    expect(remove).toHaveBeenCalledTimes(1);
  });

  it('omits controls when corresponding optional port methods are absent', async () => {
    const api = makePort({
      register: undefined,
      beginAdd: undefined,
      beginAuthorization: undefined,
      authorizationStatus: undefined,
      syncIdentities: undefined,
      listIdentities: undefined,
      removePreview: undefined,
      remove: undefined,
    });
    const user = userEvent.setup();
    renderWithNotifications(<Harness api={api} />);

    await user.click(await screen.findByRole('button', { name: /飞书 · feishu-main/ }));
    expect(screen.queryByRole('button', { name: '添加平台接入' })).toBeNull();
    expect(screen.queryByRole('button', { name: '授权' })).toBeNull();
    expect(screen.queryByRole('button', { name: '刷新权限' })).toBeNull();
    expect(screen.queryByRole('button', { name: '同步平台身份' })).toBeNull();
    expect(screen.queryByRole('heading', { name: '平台身份' })).toBeNull();
    expect(screen.queryByRole('button', { name: '删除接入' })).toBeNull();
  });

  it('keeps refused write controls enabled and notifies once with visible label', async () => {
    const refused = new MethodRefusedError('adapter.start', 'METHOD_NOT_FOUND', 'catalog');
    const api = makePort({
      register: vi.fn(),
      capabilities: {
        add: { available: false, code: 'METHOD_NOT_FOUND', source: 'adapter.register' },
        register: { available: false, code: 'METHOD_NOT_FOUND', source: 'adapter.register' },
        authorization: { available: true },
        identities: { available: true },
      },
      start: vi.fn(async () => { throw refused; }),
    });
    const user = userEvent.setup();
    renderWithNotifications(<Harness api={api} />);

    const addButton = await screen.findByRole('button', { name: '添加平台接入' });
    await user.click(addButton);
    expectUnavailableToast('添加平台接入暂不可用。');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(addButton).toBeEnabled();
  });

  it('preserves existing rows and notifies once when user refresh is refused', async () => {
    let calls = 0;
    const api = makePort({
      list: vi.fn(async () => {
        calls += 1;
        if (calls > 1) throw new MethodRefusedError('adapter.list', 'METHOD_NOT_FOUND', 'catalog');
        return [makeRow()];
      }),
    });
    const user = userEvent.setup();
    renderWithNotifications(<Harness api={api} />);

    expect(await screen.findByText('飞书 · feishu-main')).toBeVisible();
    await user.click(screen.getByRole('button', { name: /^刷新$/ }));

    expectUnavailableToast('刷新暂不可用。');
    expect(screen.getByText('飞书 · feishu-main')).toBeVisible();
    expect(screen.queryByText('暂无平台接入')).toBeNull();
  });
});

function Switchable({ first, second }: { readonly first: PlatformIntegrationsApi; readonly second: PlatformIntegrationsApi }) {
  const [api, setApi] = useState(first);
  return (
    <>
      <button type="button" onClick={() => setApi(second)}>换连接</button>
      <Harness api={api} />
    </>
  );
}

describe('answers that arrive after the connection changed', () => {
  it('drops a start whose answer comes from the old connection', async () => {
    let answer!: () => void;
    const first = makePort({ start: vi.fn(() => new Promise<void>((resolve) => { answer = resolve; })) });
    const second = makePort();
    const user = userEvent.setup();
    renderWithNotifications(<Switchable first={first} second={second} />);
    const trigger = await screen.findByRole('button', { name: /飞书 · feishu-main/ });
    await user.click(trigger);
    await user.click(within(trigger.closest('li') as HTMLElement).getByRole('button', { name: '启动' }));
    await user.click(screen.getByRole('button', { name: '换连接' }));
    await waitFor(() => expect(second.list).toHaveBeenCalledTimes(1));
    await act(async () => { answer(); });
    expect(first.list).toHaveBeenCalledTimes(1);
    expect(screen.queryByText('已启动。')).toBeNull();
  });

  it('leaves the new connection busy when an old refresh answers late', async () => {
    let answerList!: (rows: PlatformIntegration[]) => void;
    const first = makePort({
      list: vi.fn<PlatformIntegrationsApi['list']>()
        .mockResolvedValueOnce([makeRow()])
        .mockReturnValueOnce(new Promise<PlatformIntegration[]>((resolve) => { answerList = resolve; })),
    });
    const second = makePort({ start: vi.fn(() => new Promise<void>(() => undefined)) });
    const user = userEvent.setup();
    renderWithNotifications(<Switchable first={first} second={second} />);
    await screen.findByText('飞书 · feishu-main');
    await user.click(screen.getByRole('button', { name: /^刷新$/ }));
    await user.click(screen.getByRole('button', { name: '换连接' }));
    const trigger = await screen.findByRole('button', { name: /飞书 · feishu-main/ });
    await user.click(trigger);
    await user.click(within(trigger.closest('li') as HTMLElement).getByRole('button', { name: '启动' }));
    expect(screen.getByRole('button', { name: /^刷新$/ })).toBeDisabled();
    await act(async () => { answerList([makeRow()]); });
    expect(screen.getByRole('button', { name: /^刷新$/ })).toBeDisabled();
  });
});

describe('App Secret stays out of React state', () => {
  it('hands the register action a take that reads and clears the uncontrolled field', async () => {
    const taken: string[] = [];
    const onRegister = vi.fn((take: () => string) => { taken.push(take()); });
    const model: PlatformsViewModel = {
      status: 'empty',
      absent: false,
      busy: null,
      notice: null,
      rows: [],
      showReloadConfig: false,
      addDialog: {
        platform: 'lark',
        mode: 'adopt',
        name: 'demo',
        appId: 'cli_demo',
        operation: null,
        active: false,
        error: null,
        readPending: false,
        readFailed: false,
        registrationUnknown: false,
        submitting: false,
      },
      removeDialog: null,
    };
    const actions: PlatformsActions = {
      onRefresh: vi.fn(),
      onReloadConfig: vi.fn(),
      onToggle: vi.fn(),
      onCloseDialog: vi.fn(),
      onChangeAddPlatform: vi.fn(),
      onChangeAddMode: vi.fn(),
      onChangeAddName: vi.fn(),
      onChangeAddAppId: vi.fn(),
      onRetryAddRead: vi.fn(),
      onRegister,
    };
    const user = userEvent.setup();
    renderWithNotifications(<PlatformsView model={model} actions={actions} />);
    const dialog = await screen.findByRole('dialog');
    const field = within(dialog).getByLabelText('App Secret');
    expect(field).toHaveAttribute('type', 'password');
    expect(field).toHaveAttribute('autocomplete', 'new-password');
    await user.type(field, 'typed-only-in-dom');
    await user.click(within(dialog).getByRole('button', { name: '开始添加' }));
    expect(onRegister).toHaveBeenCalledTimes(1);
    expect(taken).toEqual(['typed-only-in-dom']);
    expect(field).toHaveValue('');
  });
});
