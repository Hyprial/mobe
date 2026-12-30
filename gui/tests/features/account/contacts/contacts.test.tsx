/**
 * 通讯录（P3-plan §1.5、§2.3、§6.1）：ContactsScreen 在真实组织域 provider 里渲染，组织数据走 createOrgLiveSource，
 * 显示名端口与头像端口用同一个生成客户端建，Agent 目录是注入的 AgentsApi.list；外壳是记录调用的窄接口。
 * contacts 路由在 P2 的 Agent 页合入前仍挂旧页（协调者 2026-12-09），切路由时这里改用真实外壳。
 * 断言 Agent 与成员两组、各自独立失败、无组织文案与「加入 / 创建组织」、自己没有「发消息」、行打开对象面板、
 * agent-create 不可用时没有「创建 Agent」；显示名按 owner 命中（userKey 不同也命中），identity.users.list
 * 被拒时显示 owner 段且不提示；头像只经共享加载器按 avatarKey 读取。
 */
import { renderWithNotifications } from '../../../support/notify-harness';
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ContactsScreen, createContactUsersPort, type ContactsShell } from '../../../../src/features/account';
import { ShellLayoutContext } from '../../../../src/components/shell';
import { agentDirectoryOf, followAgentDirectory, type AgentDirectoryRow, type AgentsApi } from '../../../../src/features/agents';
import { createAvatarPorts } from '../../../../src/features/avatar';
import { createOrgLiveSource, OrgDomainProvider, useOrgDomain } from '../../../../src/features/org';
import type { MethodAccess } from '../../../../src/client';
import { createGeneratedClient, type GeneratedClient } from '../../../../src/client/generated';
import type { GuiRoute, ObjectPanelSubject, ShellPopover } from '../../../../src/state/routes';
import {
  agentTarget,
  domainError,
  notServed,
  orgList,
  orgPortDouble,
  type OrgHandler,
} from '../../../support/org/shell-harness';

const NO_ORG_TEXT = '加入组织后，这里会显示 OrgFS 空间中可达的成员。';
const WRITER = `a.${'w'.repeat(26)}`;
const RESEARCH = `a.${'r'.repeat(26)}`;

function agentRow(agentId: string, displayName: string, runtime: 'online' | 'offline'): AgentDirectoryRow {
  const actor = `agent:me:node-a:${agentId}`;
  return {
    actor,
    agentId,
    uri: actor,
    displayName,
    owner: 'me',
    host: 'node-a',
    provider: null,
    model: null,
    harness: null,
    preferredHarness: null,
    capabilities: [],
    runState: { runtime } as AgentDirectoryRow['runState'],
    cwd: null,
    homeMtimeMs: null,
    createdAtMs: null,
    hasLastSessionId: null,
    lastActiveAtMs: null,
  };
}

const LOCAL_AGENTS = [agentRow(WRITER, 'Writer', 'online')];

function backend(overrides: Partial<Record<string, OrgHandler>> = {}) {
  return orgPortDouble((method, params) => {
    const override = overrides[method];
    if (override) return override(method, params);
    switch (method) {
      case 'org.list':
        return orgList([{ org: 'group-acme', role: 'owner', current: true }]);
      case 'targets':
        return { targets: [agentTarget(WRITER), { ...agentTarget(RESEARCH, ['group-acme']), displayName: 'Research' }] };
      case 'org.network':
        return {
          orgs: [params.org],
          unavailableOrgs: [],
          dataProblems: [],
          directory: {
            [String(params.org)]: [
              { deviceId: 'dev-a', owner: 'user:me', presence: 'online', updatedAt: '2026-12-09T09:30:00Z' },
              { deviceId: 'dev-b', owner: 'user:bob', presence: 'offline', updatedAt: '2026-12-09T09:30:00Z' },
            ],
          },
          self: { deviceId: 'dev-a', owner: 'user:me' },
        };
      case 'hosts':
        return { hosts: [] };
      case 'orgfs.spaces':
        return {
          spaces: [{ space_id: 'space-group-acme', name: 'acme', owner: 'user:me', created_at: '2026-12-09T09:30:00Z' }],
        };
      case 'orgfs.members':
        return {
          members: [
            { space_id: params.spaceId, user: 'user:me', mode: 'rw', added_by: 'user:me', added_at: '2026-12-09T09:30:00Z' },
            { space_id: params.spaceId, user: 'user:bob', mode: 'ro', added_by: 'user:me', added_at: '2026-12-09T09:31:00Z' },
          ],
        };
      case 'orgfs.status':
        return { space_id: params.spaceId };
      case 'orgfs.ls':
      case 'orgfs.trash':
        return { nodes: [] };
      case 'identity.users.list':
        return {
          users: [
            { owner: 'bob', userKey: 'uk-not-the-owner', displayName: 'Bob Chen', nickname: null, realName: null, kind: 'member', createdAtMs: 1, updatedAtMs: 1 },
            { owner: null, userKey: 'guest-1', displayName: 'Guest', nickname: null, realName: null, kind: 'guest', createdAtMs: 1, updatedAtMs: 1 },
          ],
        };
      case 'avatar.list':
        return { avatars: [] };
      default:
        return notServed(method);
    }
  });
}

type Port = ReturnType<typeof backend>;

function clientFor(port: Port): GeneratedClient {
  return createGeneratedClient({
    async invoke<TResult>(method: string, params: object = {}): Promise<TResult> {
      return (await port.request(method, params as Record<string, unknown>)) as TResult;
    },
  });
}

interface OpenOptions {
  readonly agents?: AgentsApi | null;
  readonly refuse?: readonly string[];
  readonly agentCreate?: boolean;
  readonly agentEdit?: boolean;
  readonly compact?: boolean;
  readonly renderRemoteAgentDetails?: Parameters<typeof ContactsScreen>[0]['renderRemoteAgentDetails'];
}

interface ShellRecord {
  readonly routes: GuiRoute[];
  readonly panels: (ObjectPanelSubject | null)[];
  readonly popovers: ShellPopover[];
  readonly toasts: string[];
}

let shellRecord: ShellRecord;

function recordingShell(): ContactsShell {
  shellRecord = { routes: [], panels: [], popovers: [], toasts: [] };
  return {
    currentOrgId: null,
    setCurrentOrgId: () => undefined,
    popover: null,
    openPopover: (popover) => shellRecord.popovers.push(popover),
    closePopover: () => undefined,
    navigate: (route) => shellRecord.routes.push(route),
    openPanel: (subject) => shellRecord.panels.push(subject),
    toast: (message) => shellRecord.toasts.push(message),
  };
}

function RefreshOrganisations() {
  const { gateway } = useOrgDomain();
  return <button type="button" onClick={() => void gateway.refresh(null)}>重读组织列表</button>;
}

async function openContacts(port: Port, options: OpenOptions = {}): Promise<HTMLElement> {
  const client = clientFor(port);
  const refused = new Set(options.refuse ?? []);
  const methodAccess: MethodAccess = (method) => (refused.has(method) ? { available: false, code: 'METHOD_NOT_FOUND' } : { available: true });
  const agents: AgentsApi | undefined = options.agents === null
    ? undefined
    : (options.agents ?? ({ list: async () => LOCAL_AGENTS } as AgentsApi));
  const users = createContactUsersPort(client, methodAccess);
  renderWithNotifications(
    <OrgDomainProvider source={createOrgLiveSource(client, methodAccess)}>
      <RefreshOrganisations />
      <ShellLayoutContext.Provider value={{ compact: options.compact ?? false, back: null, backLabel: '返回对话' }}><ContactsScreen
        shell={recordingShell()}
        access={{ chat: true, agentCreate: options.agentCreate ?? true, agentEdit: options.agentEdit ?? true }}
        agents={agents}
        chatTargets={async (kind) => (await client.targets({ kind })).targets}
        {...(users ? { users } : {})}
        avatarPorts={createAvatarPorts({ client, methodAccess })}
        renderRemoteAgentDetails={options.renderRemoteAgentDetails}
      /></ShellLayoutContext.Provider>
    </OrgDomainProvider>,
  );
  const body = await waitFor(() => {
    const root = document.querySelector<HTMLElement>('[data-page="contacts"]');
    expect(root).not.toBeNull();
    return root!;
  });
  return body.closest<HTMLElement>('.ui-shell-page')!;
}

function group(page: HTMLElement, name: 'agents' | 'members'): HTMLElement {
  const node = page.querySelector<HTMLElement>(`[data-contacts-group="${name}"]`);
  if (!node) throw new Error(`no ${name} group`);
  return node;
}

function lastPanel(): ObjectPanelSubject | null | undefined {
  return shellRecord.panels.at(-1);
}

function pendingAgentList() {
  let resolve!: (rows: readonly AgentDirectoryRow[]) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<readonly AgentDirectoryRow[]>((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

function watchedAgentDirectory(list: NonNullable<AgentsApi['list']>) {
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
  let notifyChange: (() => void) | undefined;
  const agents = followAgentDirectory({ list } as AgentsApi, notify => {
    notifyChange = () => notify('changed');
    return () => { notifyChange = undefined; };
  });
  return { agents, notifyChange: () => notifyChange!() };
}

describe('contacts', () => {
  afterEach(() => vi.restoreAllMocks());

  it('registers a local user through the generated client and reads the directory back without changing membership', async () => {
    const user = { owner: 'amie@example.invalid', userKey: 'local-amie', displayName: 'Amie', nickname: null, realName: null,
      kind: 'member', createdAtMs: 1, updatedAtMs: 1 };
    let rows: typeof user[] = [];
    const port = backend({
      'identity.users.list': () => ({ users: rows }),
      'identity.users.add': () => {
        rows = [user];
        return { user };
      },
    });
    const page = await openContacts(port);
    fireEvent.click(within(page).getByRole('button', { name: '新增本地用户' }));
    const dialog = screen.getByRole('dialog', { name: '新增本地用户' });
    fireEvent.change(within(dialog).getByLabelText(/^用户账号/), { target: { value: ' amie@example.invalid ' } });
    fireEvent.change(within(dialog).getByLabelText('显示名称'), { target: { value: ' Amie ' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '新增' }));
    expect(await within(page).findByText('Amie')).toBeInTheDocument();
    expect(port.calls.filter((call) => call.method === 'identity.users.add')).toEqual([
      { method: 'identity.users.add', params: { kind: 'member', owner: 'amie@example.invalid', displayName: 'Amie' } },
    ]);
    expect(port.calls.filter((call) => call.method === 'identity.users.list').length).toBeGreaterThanOrEqual(2);
    expect(within(group(page, 'members')).queryByText('Amie')).toBeNull();
  });

  it.each([
    ['lost response', () => { throw new Error('test response lost'); }],
    ['DAEMON_ERROR reply', () => { throw domainError('DAEMON_ERROR', 'identity.users.add', 'dispatched'); }],
    ['receipt with an owner', () => ({ user: { kind: 'guest', userKey: 'guest-2', owner: 'other@example.invalid' } })],
  ])('reads the local directory after an unknown guest result (%s) without resending the write', async (_scenario, add) => {
    const port = backend({ 'identity.users.add': add });
    const page = await openContacts(port);
    fireEvent.click(within(page).getByRole('button', { name: '新增本地用户' }));
    const dialog = screen.getByRole('dialog', { name: '新增本地用户' });
    const kind = within(dialog).getByLabelText('用户类型');
    fireEvent.change(kind, { target: { value: 'guest' } });
    const name = within(dialog).getByLabelText(/^显示名称/);
    fireEvent.change(name, { target: { value: ' Local guest ' } });
    const form = dialog.querySelector('form')!;
    fireEvent.click(within(dialog).getByRole('button', { name: '新增' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(/^结果未知。请重读本地用户，确认记录是否已经登记。$/);
    expect(within(dialog).queryByRole('button', { name: /^新增$/ })).toBeNull();
    expect(kind).toBeDisabled();
    expect(name).toBeDisabled();
    fireEvent.submit(form);
    const readCount = port.calls.filter((call) => call.method === 'identity.users.list').length;
    fireEvent.click(within(dialog).getByRole('button', { name: '重读本地用户' }));
    await waitFor(() => expect(port.calls.filter((call) => call.method === 'identity.users.list')).toHaveLength(readCount + 1));
    expect(port.calls.filter((call) => call.method === 'identity.users.add')).toEqual([
      { method: 'identity.users.add', params: { kind: 'guest', displayName: 'Local guest' } },
    ]);
  });

  it('requires a member receipt to match the submitted account', async () => {
    const port = backend({
      'identity.users.add': () => ({ user: { kind: 'member', userKey: 'local-other', owner: 'other@example.invalid' } }),
    });
    const page = await openContacts(port);
    fireEvent.click(within(page).getByRole('button', { name: '新增本地用户' }));
    const dialog = screen.getByRole('dialog', { name: '新增本地用户' });
    fireEvent.change(within(dialog).getByLabelText(/^用户账号/), { target: { value: 'amie@example.invalid' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '新增' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('结果未知');
    expect(within(dialog).getByRole('button', { name: '重读本地用户' })).toBeEnabled();
  });

  it.each([
    ['USER_EXISTS', '这个用户已登记。'],
    ['USER_OWNER_REQUIRED', '请填写用户账号。'],
    ['USER_OWNER_FORBIDDEN', '访客不能填写用户账号。'],
    ['INVALID_ARGUMENT', '请核对用户类型和账号格式。'],
    ['IDENTITY_SOURCE_UNAVAILABLE', '无法访问本地用户目录。'],
    ['IDENTITY_OVERRIDE_FORBIDDEN', '当前会话无权登记本地用户。'],
  ])('shows the fixed copy and retains the registration form on %s', async (code, text) => {
    const port = backend({ 'identity.users.add': () => { throw domainError(code, 'identity.users.add', 'dispatched'); } });
    const page = await openContacts(port);
    fireEvent.click(within(page).getByRole('button', { name: '新增本地用户' }));
    const dialog = screen.getByRole('dialog', { name: '新增本地用户' });
    const owner = within(dialog).getByLabelText(/^用户账号/);
    const name = within(dialog).getByLabelText('显示名称');
    fireEvent.change(owner, { target: { value: ' amie@example.invalid ' } });
    fireEvent.change(name, { target: { value: ' Amie ' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '新增' }));
    expect((await within(dialog).findByRole('alert')).textContent).toBe(text);
    expect(within(dialog).getByLabelText('用户类型')).toHaveValue('member');
    expect(owner).toHaveValue(' amie@example.invalid ');
    expect(name).toHaveValue(' Amie ');
    expect(within(dialog).getByRole('button', { name: '新增' })).toBeEnabled();
    expect(port.calls.filter((call) => call.method === 'identity.users.add')).toEqual([
      { method: 'identity.users.add', params: { kind: 'member', owner: 'amie@example.invalid', displayName: 'Amie' } },
    ]);
  });

  it('does not offer the local user write when the catalogue refuses it', async () => {
    const port = backend();
    const page = await openContacts(port, { refuse: ['identity.users.add'] });
    expect(within(page).queryByRole('button', { name: '新增本地用户' })).toBeNull();
    expect(port.calls.some((call) => call.method === 'identity.users.add')).toBe(false);
  });

  it('shows 未运行 for an Agent the daemon holds no process for', async () => {
    const created: AgentDirectoryRow = { ...agentRow(WRITER, 'Writer', 'offline'), runState: { runtime: 'offline', noProcess: true } };
    const page = await openContacts(backend(), { agents: { list: async () => [created] } as AgentsApi });
    const agents = group(page, 'agents');
    expect(await within(agents).findByText('Agent · 未运行')).toBeTruthy();
  });

  it('shows 正在删除 for an Agent being deleted, ahead of its online run label', async () => {
    const deleting: AgentDirectoryRow = { ...agentRow(WRITER, 'Writer', 'online'), deleting: true };
    const page = await openContacts(backend(), { agents: { list: async () => [deleting] } as AgentsApi });
    const agents = group(page, 'agents');
    expect(await within(agents).findByRole('button', { name: /^Writer\s*Agent · 正在删除$/ })).toBeTruthy();
    expect(within(agents).getByText('Agent · 正在删除')).toBeTruthy();
    expect(within(agents).queryByText('Agent · 运行中')).toBeNull();
  });

  it('lists Agents and the viewed organisation’s members, names members by owner and offers no message to oneself', async () => {
    const page = await openContacts(backend());
    const agents = group(page, 'agents');
    expect(await within(agents).findByRole('button', { name: /^Writer/ })).toBeTruthy();
    expect(within(agents).getByText('Agent · 运行中')).toBeTruthy();
    expect(await within(agents).findByRole('button', { name: /^Research/ })).toBeTruthy();
    const members = group(page, 'members');
    expect(within(members).getByRole('heading', { name: '成员 · acme' })).toBeTruthy();
    expect(await within(members).findByRole('button', { name: /^Bob Chen/ })).toBeTruthy();
    expect(within(members).getByRole('button', { name: /^me/ })).toBeTruthy();
    expect(within(members).queryByRole('button', { name: '给 me 发消息' })).toBeNull();
    expect(within(members).queryByText('Guest')).toBeNull();
    expect(page.textContent).not.toMatch(/检查并发布|删除 Agent|停止/);
  });

  it('opens the chat with the row’s target from 发消息 without opening the panel', async () => {
    const page = await openContacts(backend());
    fireEvent.click(await within(group(page, 'agents')).findByRole('button', { name: '给 Writer 发消息' }));
    expect(shellRecord.routes).toEqual([{ page: 'chat', targetUri: `agent:me:node-a:${WRITER}` }]);
    expect(shellRecord.panels).toEqual([]);
  });

  it('shows remote ownership without opening local Agent controls', async () => {
    const page = await openContacts(backend(), {
      renderRemoteAgentDetails: (agent) => <output>{agent.id}</output>,
    });
    const agent = await within(group(page, 'agents')).findByRole('button', { name: /^Research/ });
    fireEvent.click(agent);
    expect(shellRecord.panels).toEqual([]);
    const card = screen.getByRole('dialog', { name: 'Research' });
    expect(card).toHaveTextContent('所属账号');
    expect(card).toHaveTextContent('设备');
    expect(within(card).getByText(RESEARCH)).toBeTruthy();
    expect(within(card).queryByRole('button', { name: '编辑' })).toBeNull();
    fireEvent.click(within(card).getByRole('button', { name: '关闭对话框' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(shellRecord.routes).toEqual([]);
  });

  it.each([true, false])('rechecks the remote Agent target before navigating (deliverable: %s)', async (deliverable) => {
    let current = true;
    const remote = { ...agentTarget(RESEARCH, ['group-acme']), displayName: 'Research' };
    const port = backend({ targets: () => ({
      targets: [agentTarget(WRITER), ...(current ? [remote] : [])],
      orgDirectoryStatus: { 'group-acme': 'ok' },
    }) });
    const page = await openContacts(port);
    const agents = group(page, 'agents');
    const button = await within(agents).findByRole('button', { name: '给 Research 发消息' });
    current = deliverable;
    const reads = port.calls.filter((call) => call.method === 'targets').length;
    fireEvent.click(button);
    await waitFor(() => expect(port.calls.filter((call) => call.method === 'targets').length).toBeGreaterThan(reads));
    if (deliverable) {
      await waitFor(() => expect(shellRecord.routes).toEqual([{ page: 'chat', targetUri: remote.targetUri }]));
    } else {
      const unavailable = await within(agents).findByRole('button', { name: '给 Research 发消息 · 没有可发消息的地址' });
      expect(unavailable).toBeDisabled();
      expect(within(agents).getByText('没有可发消息的地址')).toBeVisible();
      expect(shellRecord.routes).toEqual([]);
    }
  });

  it('keeps the directory open when only an organisation member address exists', async () => {
    const page = await openContacts(backend());
    const members = within(group(page, 'members'));
    expect(await members.findByText('成员身份尚未核验，暂时无法私聊')).toBeTruthy();
    expect(members.queryByRole('button', { name: '给 Bob Chen 发消息' })).toBeNull();
    expect(shellRecord.routes).toEqual([]);
  });

  it.each([undefined, 'MEMBER_UNKNOWN'] as const)('explains unverified device seats after rereading (%s)', async identityError => {
    const port = backend({ 'orgfs.members': (_, params) => ({
      members: [{ space_id: params.spaceId, user: 'user:bob', mode: 'ro', added_by: 'user:me', added_at: '2' }],
      ...(identityError ? { identityError } : {}),
    }) });
    const page = await openContacts(port);
    const members = within(group(page, 'members'));
    fireEvent.click(await members.findByRole('button', { name: '重新读取成员身份' }));
    const help = await members.findByText(/重新读取不能核验账号/);
    if (identityError) expect(help.textContent).toContain('未找到匹配的成员身份');
    expect(help.textContent).toContain('账号核验邀请');
    expect(help.textContent).toContain('新组织');
    expect(help.textContent).toContain('组织地址');
    expect(members.queryByRole('button', { name: '给 Bob Chen 发消息' })).toBeNull();
    expect(shellRecord.routes).toEqual([]);
    expect(port.calls.some(call => ['message.send', 'org.join', 'org.request'].includes(call.method))).toBe(false);
  });

  it('recovers verified contacts after a roster version mismatch without reading the whole directory again', async () => {
    let outcome: 'unverified' | 'pending' | 'verified' = 'unverified';
    const port = backend({ 'orgfs.members': (_, params) => ({
      members: [{ space_id: params.spaceId, user: 'user:bob', mode: 'ro', added_by: 'user:me', added_at: '2',
        ...(outcome === 'verified' ? { uidRef: 'u.ou_aaaaaaaaaaaaaaaa' } : {}) }],
      ...(outcome === 'pending' ? { identityError: 'ROSTER_ROLLBACK' } : {}),
    }) });
    const members = within(group(await openContacts(port), 'members'));
    await members.findByRole('button', { name: '重新读取成员身份' });
    vi.useFakeTimers();
    try {
      outcome = 'pending';
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重读组织列表' })); });
      expect(members.getByText(/名册版本不一致/)).toBeInTheDocument();
      const before = port.calls.length;
      outcome = 'verified';
      await act(async () => { await vi.advanceTimersByTimeAsync(1_000); });
      expect(members.getByRole('button', { name: '给 Bob Chen 发消息' })).toBeEnabled();
      expect(port.calls.slice(before).map(call => call.method)).toEqual(['orgfs.members']);
      expect(shellRecord.routes).toEqual([]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('rechecks the current roster without leaving contacts or sending a message', async () => {
    let verified = false;
    const port = backend({ 'orgfs.members': (_, params) => ({
      members: [{ space_id: params.spaceId, user: 'user:bob', mode: 'ro', added_by: 'user:me', added_at: '2',
        ...(verified ? { uidRef: 'u.ou_aaaaaaaaaaaaaaaa' } : {}) }],
    }) });
    const page = await openContacts(port);
    const members = within(group(page, 'members'));
    const reload = await members.findByRole('button', { name: '重新读取成员身份' });
    expect(members.queryByRole('button', { name: '给 Bob Chen 发消息' })).toBeNull();
    const before = port.calls.length;
    verified = true;
    fireEvent.click(reload);
    expect(await members.findByRole('button', { name: '给 Bob Chen 发消息' })).toBeTruthy();
    const after = port.calls.slice(before);
    expect(after.filter(call => call.method === 'orgfs.members')).toHaveLength(1);
    expect(after.some(call => call.method.startsWith('org.join'))).toBe(false);
    expect(members.queryByText('重新读取成员身份')).toBeNull();
    expect(shellRecord.routes).toEqual([]);
    expect(port.calls.some(call => call.method === 'message.send')).toBe(false);
  });

  it('uses the verified UID in the viewed organisation even when the contact has a display name', async () => {
    const uidRef = 'u.ou_aaaaaaaaaaaaaaaa';
    const page = await openContacts(backend({ 'orgfs.members': (_, params) => ({
      members: [{ space_id: params.spaceId, user: 'user:bob', uidRef, mode: 'ro', added_by: 'user:me', added_at: '2' }],
    }) }));
    fireEvent.click(await within(group(page, 'members')).findByRole('button', { name: '给 Bob Chen 发消息' }));
    expect(shellRecord.routes).toEqual([{ page: 'chat', targetUri: `user:${uidRef}`, orgId: 'group-acme' }]);
  });

  it('opens the object panel for an Agent by its agent id and for a member by owner', async () => {
    const page = await openContacts(backend());
    fireEvent.click(await within(group(page, 'agents')).findByRole('button', { name: /^Writer/ }));
    expect(lastPanel()).toEqual({ kind: 'agent', agentId: WRITER });
    fireEvent.click(await within(group(page, 'members')).findByRole('button', { name: /^Bob Chen/ }));
    expect(lastPanel()).toEqual({ kind: 'person', userId: 'bob' });
  });

  it('goes to the create page from 创建 Agent', async () => {
    const page = await openContacts(backend());
    fireEvent.click(within(page).getByRole('button', { name: '创建 Agent' }));
    expect(shellRecord.routes).toEqual([{ page: 'agent-create' }]);
  });

  it('offers no 创建 Agent where the create page is unavailable', async () => {
    const page = await openContacts(backend(), { agentCreate: false });
    await within(group(page, 'agents')).findByRole('button', { name: /^Writer/ });
    expect(within(page).queryByRole('button', { name: '创建 Agent' })).toBeNull();
  });

  it('shows the owner segment and no notice when identity.users.list is not served', async () => {
    const port = backend({ 'identity.users.list': () => { throw domainError('METHOD_NOT_FOUND', 'identity.users.list'); } });
    const page = await openContacts(port);
    const members = group(page, 'members');
    expect(await within(members).findByRole('button', { name: /^bob/ })).toBeTruthy();
    await waitFor(() => expect(port.calls.some((call) => call.method === 'identity.users.list')).toBe(true));
    expect(within(members).queryByText('Bob Chen')).toBeNull();
    expect(shellRecord.toasts).toEqual([]);
    expect(within(members).queryByRole('alert')).toBeNull();
  });

  it('does not ask for names when the catalogue refuses identity.users.list', async () => {
    const port = backend();
    const page = await openContacts(port, { refuse: ['identity.users.list'] });
    const members = group(page, 'members');
    expect(await within(members).findByRole('button', { name: /^bob/ })).toBeTruthy();
    expect(port.calls.some((call) => call.method === 'identity.users.list')).toBe(false);
    expect(shellRecord.toasts).toEqual([]);
    expect(within(members).queryByRole('alert')).toBeNull();
  });

  it('says what members will appear and offers to join or create with no organisation', async () => {
    const page = await openContacts(backend({ 'org.list': () => orgList([]) }));
    const members = group(page, 'members');
    expect(await within(members).findByText(NO_ORG_TEXT)).toBeTruthy();
    fireEvent.click(within(members).getByRole('button', { name: '加入 / 创建组织' }));
    expect(shellRecord.popovers).toEqual(['org-dialog']);
    expect(await within(group(page, 'agents')).findByRole('button', { name: /^Writer/ })).toBeTruthy();
  });

  it('waits for the first local Agent read before showing organisation Agents', async () => {
    const firstRead = pendingAgentList();
    const agents = { list: () => firstRead.promise } as AgentsApi;
    const page = await openContacts(backend(), { agents });
    await within(group(page, 'members')).findByRole('button', { name: /^Bob Chen/ });
    const agentGroup = within(group(page, 'agents'));
    expect(agentGroup.getByText('正在读取 Agent')).toBeVisible();
    expect(agentGroup.queryByRole('button', { name: /^Research/ })).toBeNull();

    firstRead.resolve([agentRow(RESEARCH, 'Research', 'online')]);
    fireEvent.click(await agentGroup.findByRole('button', { name: /^Research\s*Agent · 运行中$/ }));
    expect(shellRecord.panels).toEqual([{ kind: 'agent', agentId: RESEARCH }]);
    expect(screen.queryByRole('dialog', { name: 'Research' })).toBeNull();
  });

  it.each([false, true])('waits for a fresh local read after the last subscriber leaves (first read failed: %s)', async failed => {
    const nextRead = pendingAgentList();
    const list = vi.fn(() => nextRead.promise);
    if (failed) list.mockRejectedValueOnce(new Error('initial read failed'));
    else list.mockResolvedValueOnce(LOCAL_AGENTS);
    const agents = { list } as AgentsApi;
    const firstPage = await openContacts(backend(), { agents });
    const firstGroup = within(group(firstPage, 'agents'));
    if (failed) {
      await firstGroup.findByText('Agent 读取失败');
      expect(await firstGroup.findByRole('button', { name: /^Research/ })).toBeVisible();
    } else {
      await firstGroup.findByRole('button', { name: /^Writer/ });
    }
    cleanup();

    const nextPage = await openContacts(backend(), { agents });
    await within(group(nextPage, 'members')).findByRole('button', { name: /^Bob Chen/ });
    const agentGroup = within(group(nextPage, 'agents'));
    expect(list).toHaveBeenCalledTimes(2);
    expect(agentGroup.queryByText('Agent 读取失败')).toBeNull();
    expect(agentGroup.getByText('正在读取 Agent')).toBeVisible();
    expect(agentGroup.queryByRole('button', { name: /^Research/ })).toBeNull();
    nextRead.resolve([agentRow(RESEARCH, 'Research', 'online')]);
    fireEvent.click(await agentGroup.findByRole('button', { name: /^Research\s*Agent · 运行中$/ }));
    expect(shellRecord.panels).toEqual([{ kind: 'agent', agentId: RESEARCH }]);
  });

  it('keeps members and organisation Agents on the first local Agent read failure and during retry', async () => {
    const retry = pendingAgentList();
    const list = vi.fn().mockRejectedValueOnce(new Error('agent.list 读取失败'))
      .mockReturnValueOnce(retry.promise).mockResolvedValue(LOCAL_AGENTS);
    const page = await openContacts(backend(), { agents: { list } as AgentsApi });
    const agentGroup = within(group(page, 'agents'));
    expect(await agentGroup.findByText('Agent 读取失败')).toBeVisible();
    const research = await agentGroup.findByRole('button', { name: /^Research/ });
    expect(agentGroup.queryByText('agent.list 读取失败')).toBeNull();
    expect(await within(group(page, 'members')).findByRole('button', { name: /^Bob Chen/ })).toBeVisible();
    const retryButton = agentGroup.getByRole('button', { name: '重新读取' });
    retryButton.focus();
    fireEvent.click(retryButton);
    expect(research).toBeVisible();
    expect(retryButton).toHaveFocus();
    expect(agentGroup.getByRole('button', { name: '重新读取' })).toBe(retryButton);
    expect(agentGroup.getByText('正在读取 Agent')).toBeVisible();
    expect(agentGroup.queryByText('请重新读取本机 Agent。')).toBeNull();
    fireEvent.click(retryButton);
    expect(list).toHaveBeenCalledTimes(2);

    retry.reject(new Error('second read failed'));
    expect(await agentGroup.findByText('Agent 读取失败')).toBeVisible();
    expect(list).toHaveBeenCalledTimes(2);
    expect(retryButton).toHaveFocus();
    expect(agentGroup.getByText('请重新读取本机 Agent。')).toBeVisible();
    fireEvent.click(retryButton);
    expect(await agentGroup.findByRole('button', { name: /^Writer/ })).toBeVisible();
    expect(list).toHaveBeenCalledTimes(3);
    expect(agentGroup.queryByText('Agent 读取失败')).toBeNull();
    expect(research).toBeVisible();
  });

  it('says which Agent stands at its own question and how to open it, until the question is answered', async () => {
    const row = LOCAL_AGENTS[0]!;
    const standing = (waiting: string) => ({ ...row, runState: { runtime: 'online', summaryState: 'abnormal', waiting } }) as AgentDirectoryRow;
    let current = standing('trust');
    const { agents, notifyChange } = watchedAgentDirectory(async () => [current]);
    Object.assign(agents, { cellGet: async () => ({ ok: true, snapshot: null, cell: { cellId: 'c.1', revision: 1,
      members: [{ ref: 'lead', role: 'harness' }], params: { 'cell.entry': 'lead' } } }) });
    const agentGroup = within(group(await openContacts(backend(), { agents }), 'agents'));
    const notices = () => agentGroup.queryAllByRole('status').map((node) => node.textContent);
    await waitFor(() => expect(notices()).toContain(
      `等你在终端里确认是否信任这个文件夹。请在运行它的电脑上执行 mobe agent tui attach ${row.actor} --member lead`));
    expect(agentGroup.queryByText(/运行中/)).toBeNull();

    current = standing('starting');
    act(() => notifyChange());
    expect(await agentGroup.findByText(/正在启动/)).toBeVisible();
    expect(agentGroup.queryByText(/请在运行它的电脑上|请到运行它的电脑上/)).toBeNull();

    current = row;
    act(() => notifyChange());
    expect(await agentGroup.findByText(/运行中/)).toBeVisible();
    expect(agentGroup.queryByText(/正在启动|是否信任/)).toBeNull();
  });

  it.each([false, true])('opens the choice of the model from the line in the list (phone layout: %s)', async (compact) => {
    const row = { ...LOCAL_AGENTS[0]!, runState: { runtime: 'offline', waiting: 'model' } } as AgentDirectoryRow;
    const cellGet = vi.fn();
    const agents = { list: async () => [row], cellGet } as unknown as AgentsApi;
    const agentGroup = within(group(await openContacts(backend(), { agents, compact }), 'agents'));
    fireEvent.click(await agentGroup.findByRole('button', { name: '在等选模型' }));
    expect(shellRecord.routes).toEqual([{ page: 'agent-edit', agentId: WRITER, tab: 'members', chooseModel: true }]);
    expect(shellRecord.panels).toEqual([]);
    expect(agentGroup.queryByText(/mobe agent tui attach|运行它的电脑/)).toBeNull();
    expect(cellGet).not.toHaveBeenCalled();
  });

  it('only says where to choose the model while the edit page cannot be opened', async () => {
    const row = { ...LOCAL_AGENTS[0]!, runState: { runtime: 'offline', waiting: 'model' } } as AgentDirectoryRow;
    const agents = { list: async () => [row] } as unknown as AgentsApi;
    const agentGroup = within(group(await openContacts(backend(), { agents, agentEdit: false }), 'agents'));
    expect(await agentGroup.findByText('在等选模型。请打开这个 Agent 的编辑页选择。')).toBeVisible();
    expect(agentGroup.queryByRole('button', { name: '在等选模型' })).toBeNull();
  });

  it.each(['reload', 'agents notice'] as const)('keeps organisation Agents during a %s after an empty local read', async cause => {
    const refresh = pendingAgentList();
    const list = vi.fn(() => refresh.promise).mockResolvedValueOnce([]);
    const { agents, notifyChange } = watchedAgentDirectory(list);
    const agentGroup = within(group(await openContacts(backend(), { agents }), 'agents'));
    const store = agentDirectoryOf(agents)!;
    await waitFor(() => expect(store.getSnapshot().status).toBe('ready'));
    const research = await agentGroup.findByRole('button', { name: /^Research/ });
    if (cause === 'reload') act(() => store.reload());
    else notifyChange();
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
    expect(research).toBeVisible();
    expect(agentGroup.queryByText('正在读取 Agent')).toBeNull();

    refresh.resolve(LOCAL_AGENTS);
    expect(await agentGroup.findByRole('button', { name: /^Writer/ })).toBeVisible();
    expect(research).toBeVisible();
  });

  it.each([false, true])('continues the selected Agent in its local panel after recovery unless dismissed (dismissed: %s)', async dismissed => {
    const retry = pendingAgentList();
    const list = vi.fn(() => retry.promise).mockRejectedValueOnce(new Error('agent.list 读取失败'));
    const { agents, notifyChange } = watchedAgentDirectory(list);
    const agentGroup = within(group(await openContacts(backend(), { agents }), 'agents'));
    await agentGroup.findByText('Agent 读取失败');
    const research = await agentGroup.findByRole('button', { name: /^Research/ });
    research.focus();
    fireEvent.click(research);
    const dialog = screen.getByRole('dialog', { name: 'Research' });
    expect(dialog).toHaveTextContent('所属账号');
    expect(shellRecord.panels).toEqual([]);
    if (dismissed) {
      fireEvent.click(within(dialog).getByRole('button', { name: '关闭对话框' }));
      expect(screen.queryByRole('dialog', { name: 'Research' })).toBeNull();
      expect(research).toHaveFocus();
    }

    notifyChange();
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
    expect(agentGroup.getByText('Agent 读取失败')).toBeVisible();
    expect(agentGroup.queryByText('正在读取 Agent')).toBeNull();
    if (!dismissed) expect(dialog).toBeVisible();
    retry.resolve([agentRow(RESEARCH, 'Research', 'online')]);
    expect(await agentGroup.findByRole('button', { name: /^Research\s*Agent · 运行中$/ })).toBe(research);
    expect(screen.queryByRole('dialog', { name: 'Research' })).toBeNull();
    expect(research).toHaveFocus();
    expect(shellRecord.panels).toEqual(dismissed ? [] : [{ kind: 'agent', agentId: RESEARCH }]);
  });

  it('restores focus to the remote Agent after the directory recovers without a local match', async () => {
    const list = vi.fn().mockRejectedValueOnce(new Error('initial read failed')).mockResolvedValue(LOCAL_AGENTS);
    const { agents, notifyChange } = watchedAgentDirectory(list);
    const agentGroup = within(group(await openContacts(backend(), { agents }), 'agents'));
    const research = await agentGroup.findByRole('button', { name: /^Research/ });
    research.focus();
    fireEvent.click(research);
    const dialog = screen.getByRole('dialog', { name: 'Research' });

    notifyChange();
    await agentGroup.findByRole('button', { name: /^Writer/ });
    expect(dialog).toBeVisible();
    fireEvent.click(within(dialog).getByRole('button', { name: '关闭对话框' }));
    expect(screen.queryByRole('dialog', { name: 'Research' })).toBeNull();
    expect(research).toHaveFocus();
    expect(shellRecord.panels).toEqual([]);
  });

  it('does not reopen the identity dialog when an organisation Agent disappears and returns', async () => {
    let targets = [{ ...agentTarget(RESEARCH, ['group-acme']), displayName: 'Research' }];
    const port = backend({ targets: () => ({ targets }) });
    const agentGroup = within(group(await openContacts(port), 'agents'));
    fireEvent.click(await agentGroup.findByRole('button', { name: /^Research/ }));
    expect(screen.getByRole('dialog', { name: 'Research' })).toBeVisible();

    targets = [];
    const refresh = screen.getByRole('button', { name: '重读组织列表' });
    fireEvent.click(refresh);
    await waitFor(() => expect(agentGroup.queryByRole('button', { name: /^Research/ })).toBeNull());
    expect(screen.queryByRole('dialog', { name: 'Research' })).toBeNull();

    targets = [{ ...agentTarget(RESEARCH, ['group-acme']), displayName: 'Research' }];
    fireEvent.click(refresh);
    expect(await agentGroup.findByRole('button', { name: /^Research/ })).toBeVisible();
    expect(screen.queryByRole('dialog', { name: 'Research' })).toBeNull();
    expect(shellRecord.panels).toEqual([]);
  });

  it('lists a local Agent once when several organisations also list it', async () => {
    const port = backend({
      'org.list': () => orgList([{ org: 'group-acme', current: true }, { org: 'group-beta' }]),
      targets: () => ({
        targets: [agentTarget(WRITER, ['group-acme', 'group-beta']), {
          ...agentTarget(RESEARCH, ['group-acme', 'group-beta']), displayName: 'Research',
        }],
        orgDirectoryStatus: { 'group-acme': 'ok', 'group-beta': 'ok' },
      }),
    });
    const agents = group(await openContacts(port), 'agents');
    await within(agents).findByRole('button', { name: /^Research/ });
    const rows = within(agents).getAllByRole('listitem');
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent('Writer');
    expect(rows[0]).toHaveTextContent('运行中');
    expect(rows[1]).toHaveTextContent('Research');
  });

  it('labels the directory as partial and keeps known organization Agents', async () => {
    const port = backend({ targets: () => ({
      targets: [{ ...agentTarget(RESEARCH, ['group-acme']), displayName: 'Research' }],
      orgDirectoryStatus: { 'group-acme': 'partial' },
    }) });
    const page = await openContacts(port);
    const agents = group(page, 'agents');
    expect(await within(agents).findByText('部分组织的 Agent 列表尚未确认。')).toBeInTheDocument();
    expect(within(agents).getByRole('button', { name: /^Research/ })).toBeInTheDocument();
  });

  it('keeps the local directory when the organisation Agent inventory is unavailable', async () => {
    const port = backend({ targets: () => {
      throw domainError('SERVICE_UNAVAILABLE', 'targets', 'dispatched');
    } });
    const agents = group(await openContacts(port), 'agents');
    expect(await within(agents).findByText('部分组织的 Agent 列表尚未确认。')).toBeInTheDocument();
    expect(within(agents).getAllByRole('listitem')).toHaveLength(1);
    expect(within(agents).getByRole('button', { name: /^Writer/ })).toBeInTheDocument();
    const unavailable = within(agents).getByRole('button', { name: '给 Writer 发消息 · 消息地址尚未确认' });
    expect(unavailable).toBeDisabled();
    expect(within(agents).getByText('消息地址尚未确认')).toBeVisible();
  });

  it('reports a failed list re-read over an empty organisation list', async () => {
    let fail = false;
    const port = backend({ 'org.list': () => {
      if (fail) throw domainError('INTERNAL', 'org.list', 'dispatched');
      return orgList([]);
    } });
    const page = await openContacts(port);
    const members = group(page, 'members');
    await within(members).findByText(NO_ORG_TEXT);
    fail = true;
    fireEvent.click(screen.getByRole('button', { name: '重读组织列表' }));
    expect(await within(members).findByText('成员读取失败')).toBeInTheDocument();
    expect(within(members).queryByText(NO_ORG_TEXT)).toBeNull();
    expect(await within(group(page, 'agents')).findByRole('button', { name: /^Writer/ })).toBeInTheDocument();
  });

  it('keeps the Agents when the organisation list fails', async () => {
    const page = await openContacts(backend({ 'org.list': () => { throw domainError('INTERNAL', 'org.list', 'dispatched'); } }));
    expect(await within(group(page, 'members')).findByText('成员读取失败')).toBeTruthy();
    expect(await within(group(page, 'agents')).findByRole('button', { name: /^Writer/ })).toBeTruthy();
  });

  it('draws no Agent group without an Agent source', async () => {
    const page = await openContacts(backend(), { agents: null });
    await within(group(page, 'members')).findByRole('button', { name: /^Bob Chen/ });
    expect(page.querySelector('[data-contacts-group="agents"]')).toBeNull();
  });

  it('reads avatars through the shared loader by avatar key', async () => {
    const port = backend();
    const page = await openContacts(port);
    await within(group(page, 'members')).findByRole('button', { name: /^Bob Chen/ });
    await waitFor(() => {
      const subjects = port.calls
        .filter((call) => call.method === 'avatar.list')
        .flatMap((call) => call.params.subjects as string[]);
      expect(subjects).toEqual(expect.arrayContaining([WRITER, RESEARCH, 'user:bob', 'user:me']));
    });
    expect(port.calls.filter((call) => call.method.startsWith('avatar.') && call.method !== 'avatar.list')).toEqual([]);
  });

  it('sends no avatar request where the catalogue refuses avatar.list', async () => {
    const port = backend();
    const page = await openContacts(port, { refuse: ['avatar.list', 'avatar.image.read'] });
    await within(group(page, 'members')).findByRole('button', { name: /^Bob Chen/ });
    expect(port.calls.some((call) => call.method.startsWith('avatar.'))).toBe(false);
  });
});
