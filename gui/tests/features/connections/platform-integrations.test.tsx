/**
 * Decision record (GUI rework P4 layer C, 2026-12-09):
 * - Rebound integration UI tests from PlatformIntegrationsSection /
 *   PlatformIntegrationDetail to usePlatformsController + PlatformsView.
 * - Replaced the retired platform-integrations-double helper with a local typed
 *   PlatformIntegrationsApi port stub (no daemon method-name dispatch).
 */
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import {
  PlatformsView,
  usePlatformsController,
  type AdapterAuthorization,
  type AdapterIdentityRow,
  type AdapterOperation,
  type PlatformIntegration,
  type PlatformIntegrationsApi,
} from '../../../src/features/connections';

beforeAll(() => {
  window.Element.prototype.hasPointerCapture ??= () => false;
  window.Element.prototype.releasePointerCapture ??= () => {};
  window.Element.prototype.setPointerCapture ??= () => {};
  window.HTMLElement.prototype.scrollIntoView ??= () => {};
});

function Harness({ api }: { readonly api: PlatformIntegrationsApi }) {
  const { model, actions } = usePlatformsController(api);
  return <PlatformsView model={model} actions={actions} />;
}

interface PortSeed {
  readonly integrations?: readonly PlatformIntegration[];
  readonly identities?: Readonly<Record<string, readonly AdapterIdentityRow[]>>;
}

function defaultIntegration(name = 'feishu-main'): PlatformIntegration {
  return {
    name,
    provider: 'lark',
    status: 'stopped',
    configured: true,
    desired: false,
    processRunning: false,
    online: false,
    boundAgent: null,
    authorization: {
      adapter: name,
      appId: 'cli_mock',
      state: 'unauthorized',
      capabilities: [],
      missingCapabilities: ['message-send', 'receive-p2p', 'receive-group-mention'],
      checkedAt: Date.now(),
    },
    identities: { state: 'not-synced', count: 0 },
  };
}

function makePort(seed: PortSeed = {}): PlatformIntegrationsApi {
  let seq = 0;
  let rows: PlatformIntegration[] = [...(seed.integrations ?? [defaultIntegration()])];
  const identityRows: Record<string, readonly AdapterIdentityRow[]> = { ...(seed.identities ?? {}) };
  rows = rows.map((row) => {
    const known = identityRows[row.name];
    return known && known.length > 0 && row.identities.state === 'not-synced'
      ? { ...row, identities: { state: 'synced' as const, count: known.length } }
      : row;
  });
  const ops = new Map<string, AdapterOperation>();

  const find = (name: string): PlatformIntegration => {
    const row = rows.find((item) => item.name === name);
    if (!row) throw new Error('平台接入不存在。');
    return row;
  };
  const replace = (name: string, fn: (row: PlatformIntegration) => PlatformIntegration) => {
    rows = rows.map((row) => (row.name === name ? fn(row) : row));
  };
  const appendRow = (name: string, appId: string) => {
    rows = [...rows, {
      ...defaultIntegration(name),
      authorization: {
        ...defaultIntegration(name).authorization,
        appId,
      },
    }];
    identityRows[name] = [];
  };

  return {
    capabilities: {
      add: { available: true },
      register: { available: true },
      onboard: { available: true },
      authorization: { available: true },
      identities: { available: true },
    },
    list: vi.fn(async () => rows.map((row) => ({ ...row }))),
    start: vi.fn(async (name) => {
      replace(name, (row) => ({ ...row, desired: true, processRunning: true, online: true, status: 'online' }));
    }),
    stop: vi.fn(async (name) => {
      replace(name, (row) => ({ ...row, desired: false, processRunning: false, online: false, status: 'stopped' }));
    }),
    reload: vi.fn(async () => {}),
    authorizationStatus: vi.fn(async (name) => ({ ...find(name).authorization })),
    register: vi.fn(async (input) => {
      appendRow(input.name, input.appId);
      return {
        ok: true as const,
        adapter: { provider: 'lark' as const, name: input.name, appId: input.appId },
        configured: true as const,
        reloaded: true,
        nextAction: 'none' as const,
      };
    }),
    beginAdd: vi.fn(async (input) => {
      seq += 1;
      const op: AdapterOperation = {
        operationId: `op-${seq}`,
        adapter: input.name,
        provider: input.provider,
        kind: 'add',
        status: input.mode === 'adopt' ? 'succeeded' : 'awaiting_user',
        simulated: true,
      };
      if (input.mode === 'adopt') appendRow(input.name, input.appId ?? 'cli_mock');
      ops.set(op.operationId, op);
      return op;
    }),
    addOperation: vi.fn(async (operationId) => {
      const op = ops.get(operationId);
      if (!op) throw new Error('操作不存在。');
      if (op.status === 'awaiting_user' || op.status === 'checking') {
        appendRow(op.adapter, 'cli_new');
        const done: AdapterOperation = { ...op, status: 'succeeded', configured: true, reloaded: true, nextAction: 'none' };
        ops.set(operationId, done);
        return done;
      }
      return op;
    }),
    cancelAdd: vi.fn(async (operationId) => {
      const op = ops.get(operationId);
      if (!op) throw new Error('操作不存在。');
      const cancelled: AdapterOperation = { ...op, status: 'cancelled' };
      ops.set(operationId, cancelled);
      return cancelled;
    }),
    beginAuthorization: vi.fn(async (name) => {
      seq += 1;
      const row = find(name);
      const op: AdapterOperation = {
        operationId: `auth-${seq}`,
        adapter: name,
        provider: row.provider,
        kind: 'authorization',
        status: 'awaiting_user',
        simulated: true,
      };
      ops.set(op.operationId, op);
      return op;
    }),
    authorizationOperation: vi.fn(async (operationId) => {
      const op = ops.get(operationId);
      if (!op) throw new Error('操作不存在。');
      const row = find(op.adapter);
      const authorization: AdapterAuthorization = {
        ...row.authorization,
        state: 'authorized',
        capabilities: ['message-send', 'receive-p2p', 'receive-group-mention'],
        missingCapabilities: [],
        checkedAt: Date.now(),
      };
      replace(op.adapter, (current) => ({ ...current, authorization }));
      const done: AdapterOperation = { ...op, status: 'succeeded', authorization };
      ops.set(operationId, done);
      return done;
    }),
    cancelAuthorization: vi.fn(async (operationId) => {
      const op = ops.get(operationId);
      if (!op) throw new Error('操作不存在。');
      const cancelled: AdapterOperation = { ...op, status: 'cancelled' };
      ops.set(operationId, cancelled);
      return cancelled;
    }),
    syncIdentities: vi.fn(async (name) => {
      const row = find(name);
      const appId = row.authorization.appId ?? `app-${name}`;
      const now = Date.now();
      const observed: AdapterIdentityRow[] = [
        { kind: 'app', platformId: appId, displayName: name, unionId: null, standing: 'observed', source: `bot-info:${appId}`, firstSeenMs: now, lastSeenMs: now },
        { kind: 'bot', platformId: 'ou_mock_bot', displayName: name, unionId: null, standing: 'observed', source: `bot-info:${appId}`, firstSeenMs: now, lastSeenMs: now },
        { kind: 'user', platformId: 'ou_mock_user', displayName: '张三', unionId: null, standing: 'observed', source: 'chat-members:oc_mock_chat', firstSeenMs: now, lastSeenMs: now },
      ];
      const stored = new Map((identityRows[name] ?? []).map((item) => [`${item.kind}:${item.platformId}`, item]));
      for (const item of observed) {
        const key = `${item.kind}:${item.platformId}`;
        const prev = stored.get(key);
        stored.set(key, prev ? { ...prev, displayName: item.displayName ?? prev.displayName, lastSeenMs: item.lastSeenMs } : item);
      }
      const merged = [...stored.values()];
      identityRows[name] = merged;
      replace(name, (current) => ({ ...current, identities: { state: 'synced', count: merged.length } }));
      return {
        adapter: name,
        ok: true,
        appId,
        bot: { openId: 'ou_mock_bot', appName: name },
        chats: [{ chatId: 'oc_mock_chat', name: '示例群', memberTotal: 1, membersRecorded: 1, complete: true }],
        chatsComplete: true,
        identitiesRecorded: observed.length,
        errors: [],
      };
    }),
    listIdentities: vi.fn(async (name) => {
      find(name);
      const identities = (identityRows[name] ?? []).map((item) => ({ ...item }));
      return { adapter: name, count: identities.length, identities };
    }),
    removePreview: vi.fn(async (name) => {
      const row = find(name);
      return {
        operationId: `rm-${name}`,
        name: row.name,
        provider: row.provider,
        boundAgent: row.boundAgent,
        online: row.online,
        processRunning: row.processRunning,
      };
    }),
    remove: vi.fn(async (name, expected) => {
      if (expected.processRunning) throw new Error('请先停止平台接入。');
      rows = rows.filter((row) => row.name !== name);
      delete identityRows[name];
    }),
  };
}

function renderSection(api: PlatformIntegrationsApi = makePort()) {
  const user = userEvent.setup();
  const view = render(<Harness api={api} />);
  return { user, api, view };
}

async function openDetail(
  user: ReturnType<typeof userEvent.setup>,
  name = 'feishu-main',
): Promise<HTMLElement> {
  const list = await screen.findByRole('list', { name: '平台接入列表' });
  const trigger = within(list).getByRole('button', { name: new RegExp(`飞书 · ${name}`) });
  const row = trigger.closest('li') as HTMLElement;
  await user.click(trigger);
  return row;
}

describe('平台接入模块', () => {
  it('shows global configuration reload below the list only after an integration exists', async () => {
    const api = makePort({ integrations: [] });
    const { user } = renderSection(api);
    await screen.findByText('暂无平台接入');
    expect(screen.queryByRole('button', { name: '重新加载全部配置' })).toBeNull();
    await api.beginAdd!({ provider: 'lark', name: 'configured', mode: 'adopt', appId: 'cli_test', secret: 'fake' });
    await user.click(screen.getByRole('button', { name: /^刷新$/ }));
    const list = await screen.findByRole('list', { name: '平台接入列表' });
    const reload = screen.getByRole('button', { name: '重新加载全部配置' });
    expect(list.compareDocumentPosition(reload) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(list).queryByRole('button', { name: '重新加载全部配置' })).toBeNull();
  });

  it('offers only supported platforms and clears cancelled progress when changing mode', async () => {
    const { user, api } = renderSection();
    await screen.findByRole('list', { name: '平台接入列表' });
    await user.click(screen.getByRole('button', { name: '添加平台接入' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByLabelText('平台'));
    expect(screen.getAllByRole('option')).toHaveLength(1);
    await user.click(screen.getByRole('option', { name: '飞书' }));
    await user.type(within(dialog).getByLabelText('名称'), 'cancelled-app');
    await user.click(within(dialog).getByRole('button', { name: '开始添加' }));
    await user.click(await within(dialog).findByRole('button', { name: '取消添加' }));
    expect(await within(dialog).findByText('已取消（模拟）')).toBeVisible();
    expect(within(dialog).queryByRole('link')).toBeNull();
    expect(within(dialog).queryByText(/有效期至/)).toBeNull();
    await user.click(within(dialog).getByLabelText('使用已有应用'));
    expect(within(dialog).queryByText(/已取消/)).toBeNull();
    await user.type(within(dialog).getByLabelText('App ID'), 'cli_adopted');
    await user.type(within(dialog).getByLabelText('App Secret'), 'fake-only');
    await user.click(within(dialog).getByRole('button', { name: '开始添加' }));
    expect(await screen.findByText('飞书 · cancelled-app')).toBeVisible();
    expect((await api.list()).filter((row) => row.name === 'cancelled-app')).toHaveLength(1);
  });

  it('shows observed grants and required gaps without claiming unknown authorization is empty', async () => {
    const seed = defaultIntegration();
    const api = makePort({
      integrations: [{
        ...seed,
        authorization: { ...seed.authorization, capabilities: ['message-send', 'vendor-extra'], missingCapabilities: ['receive-p2p'] },
      }],
    });
    const { user } = renderSection(api);
    const row = await openDetail(user);
    expect(within(within(row).getByRole('list', { name: '已授权权限' })).getByText('message-send')).toBeVisible();
    expect(within(row).getByText('vendor-extra')).toBeVisible();
    const missing = within(row).getByRole('list', { name: '缺少权限' });
    expect(within(missing).getByText('receive-p2p')).toBeVisible();
    expect(missing).toHaveClass('platforms-error');
  });

  it('keeps real authorization links manual and hides expired links', async () => {
    const base = makePort();
    const operation: AdapterOperation = {
      operationId: 'real-op', adapter: 'real-app', provider: 'lark', kind: 'add', status: 'awaiting_user',
      verificationUrl: 'https://accounts.feishu.cn/device?code=test-placeholder', expiresAt: Date.now() + 300_000,
    };
    const begin = vi.fn(async () => operation);
    const api: PlatformIntegrationsApi = {
      ...base,
      beginAdd: begin,
      addOperation: vi.fn(async () => ({ ...operation, status: 'expired' as const })),
    };
    const open = vi.spyOn(window, 'open').mockImplementation(() => null);
    const { user } = renderSection(api);
    await screen.findByRole('list', { name: '平台接入列表' });
    await user.click(screen.getByRole('button', { name: '添加平台接入' }));
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('名称'), 'real-app');
    await user.click(within(dialog).getByRole('button', { name: '开始添加' }));
    expect(await within(dialog).findByRole('link', { name: '打开平台授权页面' })).toHaveAttribute('href', operation.verificationUrl);
    expect(open).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole('button', { name: '刷新添加状态' }));
    expect(await within(dialog).findByText('已过期')).toBeVisible();
    expect(within(dialog).queryByRole('link')).toBeNull();
    expect(within(dialog).queryByText(/有效期至/)).toBeNull();
    expect(begin).toHaveBeenCalledTimes(1);
    open.mockRestore();
  });

  it('offers only progress actions while adding or authorizing an app', async () => {
    const { user, api } = renderSection();
    const begin = vi.spyOn(api, 'beginAdd');
    const row = await openDetail(user);
    await user.click(within(row).getByRole('button', { name: '授权' }));
    expect(await within(row).findByRole('button', { name: '刷新授权状态' })).toBeEnabled();
    expect(within(row).queryByRole('button', { name: '授权' })).toBeNull();
    await user.click(screen.getByRole('button', { name: '添加平台接入' }));
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('名称'), 'feishu-progress');
    await user.click(within(dialog).getByRole('button', { name: '开始添加' }));
    expect(await within(dialog).findByRole('button', { name: '刷新添加状态' })).toBeEnabled();
    expect(within(dialog).queryByRole('button', { name: '开始添加' })).toBeNull();
    expect(within(dialog).getByLabelText('名称')).toBeDisabled();
    expect(begin).toHaveBeenCalledTimes(1);
    await user.click(within(dialog).getByRole('button', { name: /^关闭$/ }));
    await user.click(screen.getByRole('button', { name: '添加平台接入' }));
    const resumed = await screen.findByRole('dialog');
    expect(within(resumed).getByRole('button', { name: '刷新添加状态' })).toBeEnabled();
    expect(within(resumed).getByLabelText('名称')).toHaveValue('feishu-progress');
    expect(within(resumed).queryByRole('button', { name: '开始添加' })).toBeNull();
    expect(begin).toHaveBeenCalledTimes(1);
  });

  it('renders prototype row summary and keeps lifecycle actions in the expanded detail', async () => {
    const { user } = renderSection();
    const list = await screen.findByRole('list', { name: '平台接入列表' });
    const trigger = within(list).getByRole('button', { name: /飞书 · feishu-main/ });
    const row = trigger.closest('li') as HTMLElement;
    expect(within(trigger).getByText('空闲')).toBeVisible();
    expect(within(row).queryByRole('button', { name: '授权' })).toBeNull();
    expect(within(row).queryByRole('button', { name: '启动' })).toBeNull();
    expect(within(row).queryByRole('button', { name: '删除接入' })).toBeNull();
    expect(trigger).toHaveAttribute('aria-expanded', 'false');

    await user.click(trigger);

    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    expect(within(row).getByRole('button', { name: '授权' })).toBeEnabled();
    expect(within(row).getByRole('button', { name: '同步平台身份' })).toBeEnabled();
    expect(within(row).getByRole('button', { name: '启动' })).toBeEnabled();
    expect(within(row).getByRole('button', { name: '删除接入' })).toBeEnabled();
    expect(within(row).queryByRole('heading', { name: '删除接入' })).toBeNull();
    expect(within(row).queryByRole('button', { name: /绑定/ })).toBeNull();
    expect(within(row).queryByText('绑定与解绑在 Agent 配置中修改。')).toBeNull();
    expect(within(row).queryByText('由平台管理员批准应用权限。')).toBeNull();
    expect(within(row).queryByText('显示平台上已记录的应用、机器人和用户。')).toBeNull();
  });

  it('starts and stops an integration from its detail', async () => {
    const { user } = renderSection();
    const row = await openDetail(user);
    await user.click(within(row).getByRole('button', { name: '启动' }));
    expect(await within(row).findAllByText('运行：在线')).not.toHaveLength(0);
    await user.click(within(row).getByRole('button', { name: '停止' }));
    expect(await within(row).findAllByText('运行：离线')).not.toHaveLength(0);
  });

  it('reloads daemon adapter configs as a separate action from status refresh', async () => {
    const base = makePort();
    const reload = vi.spyOn(base, 'reload');
    const list = vi.spyOn(base, 'list');
    const { user } = renderSection(base);
    await screen.findByRole('list', { name: '平台接入列表' });

    await user.click(screen.getByRole('button', { name: /^刷新$/ }));
    expect(list).toHaveBeenCalledTimes(2);
    expect(reload).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: '重新加载全部配置' }));

    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
    expect(await screen.findByText('已重新加载接入配置。')).toBeInTheDocument();
  });

  it('completes simulated authorization without sending a fake code to the real platform', async () => {
    const { user } = renderSection();
    const row = await openDetail(user);
    await user.click(within(row).getByRole('button', { name: '授权' }));
    expect(await within(row).findByText('等待平台确认（模拟）')).toBeInTheDocument();
    expect(within(row).queryByRole('link', { name: '打开平台授权页面' })).toBeNull();
    await user.click(within(row).getByRole('button', { name: '刷新授权状态' }));
    expect(await within(row).findByRole('list', { name: '已授权权限' })).toBeVisible();
    expect(within(row).getByRole('button', { name: '重新授权' })).toBeInTheDocument();
    const granted = within(row).getByRole('list', { name: '已授权权限' });
    expect(within(granted).getByText('message-send')).toBeVisible();
    expect(within(granted).getByText('receive-p2p')).toBeVisible();
    expect(within(granted).getByText('receive-group-mention')).toBeVisible();
    expect(within(row).queryByRole('list', { name: '缺少权限' })).toBeNull();
  });

  it('adds a new app through the create flow and keeps the secret out of the page', async () => {
    const { user } = renderSection();
    await screen.findByRole('list', { name: '平台接入列表' });
    await user.click(screen.getByRole('button', { name: '添加平台接入' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByLabelText('平台')).toBeInTheDocument();
    await user.type(within(dialog).getByLabelText('名称'), 'feishu-second');
    await user.click(within(dialog).getByRole('button', { name: '开始添加' }));

    expect(await within(dialog).findByText('等待平台确认（模拟）')).toBeInTheDocument();
    expect(within(dialog).queryByRole('link', { name: '打开平台授权页面' })).toBeNull();
    await user.click(within(dialog).getByRole('button', { name: '刷新添加状态' }));
    await screen.findByText('飞书 · feishu-second');
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('adopts an existing app with app id and secret', async () => {
    const { user } = renderSection();
    await screen.findByRole('list', { name: '平台接入列表' });
    await user.click(screen.getByRole('button', { name: '添加平台接入' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByLabelText('使用已有应用'));
    await user.type(within(dialog).getByLabelText('名称'), 'feishu-existing');
    await user.type(within(dialog).getByLabelText('App ID'), 'cli_existing');
    await user.type(within(dialog).getByLabelText('App Secret'), 'qa-fake-secret');
    await user.click(within(dialog).getByRole('button', { name: '开始添加' }));

    expect(await screen.findByText('飞书 · feishu-existing')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.body.textContent).not.toContain('qa-fake-secret');
  });

  it('syncs platform identities and renders observed rows without inventing an owner', async () => {
    const { user } = renderSection();
    const row = await openDetail(user);
    await user.click(within(row).getByRole('button', { name: '同步平台身份' }));
    expect(await screen.findByText('平台身份已同步：3 个。')).toBeInTheDocument();
    expect(within(row).getAllByText('已同步 3 个身份').length).toBeGreaterThan(0);

    const table = await within(row).findByRole('table', { name: '平台身份明细' });
    expect(within(table).getAllByText('已采集')).toHaveLength(3);
    expect(within(table).getByRole('columnheader', { name: '记录状态' })).toBeVisible();
    expect(within(table).queryByRole('columnheader', { name: 'mobe 账号' })).toBeNull();
    expect(within(table).queryByRole('columnheader', { name: '身份绑定' })).toBeNull();
    expect(within(table).queryByRole('button', { name: '查询绑定' })).toBeNull();
    expect(within(table).queryByRole('button', { name: '配置绑定' })).toBeNull();
    expect(within(table).getByText('机器人')).toBeVisible();
    expect(within(table).getByText('张三')).toBeVisible();
    expect(within(table).getByText('ou_mock_user')).toBeVisible();
    expect(within(table).getByText('chat-members:oc_mock_chat')).toBeVisible();
    expect(within(table).queryByText('已核验')).toBeNull();
  });

  it('keeps an existing verified identity row when syncing observations', async () => {
    const api = makePort({
      identities: {
        'feishu-main': [{
          kind: 'user',
          platformId: 'ou_verified',
          displayName: '李四',
          unionId: 'on_verified',
          standing: 'verified',
          source: 'test-verified',
          firstSeenMs: 1,
          lastSeenMs: 1,
        }],
      },
    });
    const { user } = renderSection(api);
    const row = await openDetail(user);

    const before = await within(row).findByRole('table', { name: '平台身份明细' });
    expect(within(before).getByText('李四')).toBeVisible();
    expect(within(before).getByText('已核验')).toBeVisible();

    await user.click(within(row).getByRole('button', { name: '同步平台身份' }));
    expect(await screen.findByText('平台身份已同步：3 个。')).toBeInTheDocument();
    const table = await within(row).findByRole('table', { name: '平台身份明细' });
    expect(within(table).getByText('李四')).toBeVisible();
    expect(within(table).getByText('已核验')).toBeVisible();
    expect(within(table).getByText('张三')).toBeVisible();
    expect(within(table).queryByRole('columnheader', { name: 'mobe 账号' })).toBeNull();
  });

  it('does not show rows from a stale list after switching platforms', async () => {
    let finishOld!: (value: Awaited<ReturnType<NonNullable<PlatformIntegrationsApi['listIdentities']>>>) => void;
    const listIdentities = vi.fn()
      .mockReturnValueOnce(new Promise((resolve) => { finishOld = resolve; }))
      .mockResolvedValue({ adapter: 'new', count: 0, identities: [] });
    const api = makePort({
      integrations: [defaultIntegration('feishu-main'), defaultIntegration('new')],
    });
    api.listIdentities = listIdentities;
    const { user } = renderSection(api);

    await openDetail(user, 'feishu-main');
    await openDetail(user, 'new');
    await waitFor(() => expect(listIdentities).toHaveBeenCalledWith('new'));
    await act(async () => finishOld({
      adapter: 'feishu-main',
      count: 1,
      identities: [{
        kind: 'user',
        platformId: 'ou_stale',
        displayName: 'Old user',
        unionId: null,
        standing: 'observed',
        source: 'test',
        firstSeenMs: 1,
        lastSeenMs: 1,
      }],
    }));
    expect(screen.queryByText('ou_stale')).toBeNull();
  });

  it.each([['name', false], ['api', false], ['name', true], ['api', true]] as const)(
    'ignores old sync after a %s switch (new sync pending: %s)',
    async (change, newPending) => {
      const data = (adapter: string, id: string) => ({
        adapter,
        count: 1,
        identities: [{
          kind: 'user' as const,
          platformId: id,
          displayName: id,
          unionId: null,
          standing: 'observed' as const,
          source: 'test',
          firstSeenMs: 1,
          lastSeenMs: 1,
        }],
      });
      const report = (adapter: string) => ({
        adapter,
        ok: true,
        appId: 'cli_mock',
        bot: { openId: 'ou_bot', appName: adapter },
        chats: [],
        chatsComplete: true,
        identitiesRecorded: 1,
        errors: [],
      });
      let finishOld!: () => void;
      let finishNew!: () => void;
      const oldSync = vi.fn(() => new Promise<ReturnType<typeof report>>((resolve) => {
        finishOld = () => resolve(report('feishu-main'));
      }));
      const newSync = vi.fn(() => new Promise<ReturnType<typeof report>>((resolve) => {
        finishNew = () => resolve(report(change === 'name' ? 'new' : 'feishu-main'));
      }));
      const base = makePort({
        integrations: change === 'name'
          ? [defaultIntegration('feishu-main'), defaultIntegration('new')]
          : [defaultIntegration('feishu-main')],
      });
      const api: PlatformIntegrationsApi = {
        ...base,
        listIdentities: vi.fn(async (name) => data(name, name === 'feishu-main' ? 'ou_old' : 'ou_new')),
        syncIdentities: vi.fn(async (name) => (name === 'feishu-main' ? oldSync() : newSync())),
      };
      const nextApi: PlatformIntegrationsApi = {
        ...base,
        listIdentities: vi.fn(async (name) => data(name, 'ou_new')),
        syncIdentities: newSync,
      };
      const { user, view } = renderSection(api);
      await openDetail(user, 'feishu-main');
      await screen.findAllByText('ou_old');
      await user.click(screen.getByRole('button', { name: '同步平台身份' }));

      if (change === 'name') {
        await openDetail(user, 'new');
      } else {
        view.rerender(<Harness api={nextApi} />);
        await openDetail(user, 'feishu-main');
      }
      await screen.findAllByText('ou_new');

      if (newPending) await user.click(screen.getByRole('button', { name: '同步平台身份' }));
      await act(async () => finishOld());
      expect(screen.queryAllByText('ou_old')).toHaveLength(0);
      expect(screen.getAllByText('ou_new').length).toBeGreaterThan(0);

      if (!newPending) await user.click(screen.getByRole('button', { name: '同步平台身份' }));
      expect(newSync).toHaveBeenCalledTimes(1);
      expect(screen.getByRole('button', { name: '同步平台身份' })).toBeDisabled();
      await act(async () => finishNew());
      await waitFor(() => expect(screen.getByRole('button', { name: '同步平台身份' })).toBeEnabled());
    },
  );

  it('previews and removes an integration after confirmation', async () => {
    const { user } = renderSection();
    const row = await openDetail(user);
    await user.click(within(row).getByRole('button', { name: '删除接入' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('绑定 Agent：未绑定')).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: '确认删除' }));
    expect(await screen.findByText('暂无平台接入')).toBeInTheDocument();
  });

  it('removes a stopped integration even when an Agent is still bound', async () => {
    const api = makePort({
      integrations: [{
        name: 'feishu-bound',
        provider: 'lark',
        status: 'stopped',
        configured: true,
        desired: false,
        processRunning: false,
        online: false,
        boundAgent: 'agent:owner:node:worker',
        authorization: {
          adapter: 'feishu-bound',
          appId: 'cli_bound',
          state: 'authorized',
          capabilities: ['im:message'],
          missingCapabilities: [],
          checkedAt: 1,
        },
        identities: { state: 'synced', count: 1 },
      }],
    });
    const { user } = renderSection(api);
    const list = await screen.findByRole('list', { name: '平台接入列表' });
    expect(within(list).getByText('绑给 agent:owner:node:worker')).toBeVisible();
    const row = await openDetail(user, 'feishu-bound');
    await user.click(within(row).getByRole('button', { name: '删除接入' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('绑定 Agent：agent:owner:node:worker')).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: '确认删除' }));
    expect(await screen.findByText('暂无平台接入')).toBeInTheDocument();
  });

  it('keeps controls operable and shows no explanation when capabilities are refused', async () => {
    const api = makePort();
    const refused = (source: string) => ({ available: false, code: 'METHOD_NOT_FOUND', source });
    const unavailable: PlatformIntegrationsApi = {
      ...api,
      capabilities: {
        add: refused('adapter.register'),
        authorization: refused('adapter.authorization.begin'),
        identities: refused('adapter.identities.sync'),
      },
    };
    const { user } = renderSection(unavailable);
    const row = await openDetail(user);
    expect(screen.getByRole('button', { name: '添加平台接入' })).toBeEnabled();
    expect(within(row).getByRole('button', { name: '授权' })).toBeEnabled();
    expect(within(row).getByRole('button', { name: '同步平台身份' })).toBeEnabled();
    expect(within(row).getByRole('button', { name: '删除接入' })).toBeEnabled();
    expect(document.body.textContent ?? '').not.toMatch(/尚未提供|不可用/);
  });
});
