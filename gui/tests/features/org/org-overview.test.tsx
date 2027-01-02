/**
 * 组织概览页（P3-plan §1.3、§1.6、§6.1）：真实外壳 + 产品 org 路由模块，数据经 createOrgLiveSource 与生成客户端。
 * 断言页签按数据出现、统计卡未知显示「—」、所有者才有写入口、子组织机器页签只给根组织入口、
 * 文件页签只读，以及旧账号邀请入口在契约过渡时隐藏。
 */
import type { ReactNode } from 'react';
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { DomainError, type RequestDiagnostics } from '../../../src/client';
import { createUnwiredGateway, OrgDomainProvider, UNWIRED_SNAPSHOT, useViewedOrgDetail, type OrgDetail, type OrgGateway, type OrgResult, type OrgSummary } from '../../../src/features/org';
import type { GuiRoute } from '../../../src/state/routes';
import {
  agentTarget,
  domainError,
  harnessRoute,
  harnessShell,
  mountOrgShell,
  notServed,
  orgList,
  orgPortDouble,
  refreshOrgList,
  renderOrgShell,
  type OrgHandler,
} from '../../support/org/shell-harness';

const ORGS = orgList([
  { org: 'group-acme', role: 'owner', current: true },
  { org: 'group-design', role: 'owner', parent: 'group-acme' },
  { org: 'group-beta', role: 'member' },
]);

function node(space: string, path: string, kind: 'dir' | 'doc') {
  return {
    node_id: `${space}:${path}`,
    path,
    name: path.split('/').pop(),
    kind,
    modified_by: 'user:me',
    space_id: space,
    uri: `orgfs:${space}/${path}`,
    version: '1',
  };
}

function network(org: string) {
  return {
    orgs: [org],
    unavailableOrgs: [],
    dataProblems: [],
    directory: {
      [org]: org === 'group-design' ? [] : [
        { deviceId: 'dev-a', owner: 'user:me', presence: 'online', updatedAt: '2026-12-09T09:30:00Z' },
        { deviceId: 'dev-b', owner: 'user:bob', presence: 'offline', updatedAt: '2026-12-09T09:30:00Z' },
      ],
    },
    self: { deviceId: 'dev-a', owner: 'user:me' },
  };
}

function verifiedInvite(link: string) {
  return {
    org: 'group-acme', spaceId: 'space-acme', aclSpaceId: 'acl-acme',
    link, deepLink: link, invite: 'mobe-invite:v4:test-credential', command: `mobe org join '${link}'`,
    expiresAt: new Date(Date.now() + 60_000).toISOString(),
  };
}

function inviteFailure(code: string, dispatch: RequestDiagnostics['dispatch'], status: number) {
  const data = code === 'ORG_ACTOR_TIMEOUT' ? { timeoutSeconds: 10 }
    : code === 'HTTP_NOT_READY' ? { reason: 'ACCOUNT_REQUIRED' } : null;
  return new DomainError(code, code, data, {
    method: 'org.invite', status, dispatch, requestId: null, catalogDigest: null,
    attempts: 1, startedAt: 0, durationMs: 1,
  });
}

function backend(overrides: Partial<Record<string, OrgHandler>> = {}) {
  return orgPortDouble((method, params) => {
    const override = overrides[method];
    if (override) return override(method, params);
    switch (method) {
      case 'org.list':
        return ORGS;
      case 'targets':
        return {
          targets: [agentTarget('a.writer', ['group-acme']), agentTarget('a.research', ['group-acme', 'group-design'])],
        };
      case 'org.network':
        return network(String(params.org));
      case 'hosts':
        return { hosts: [] };
      case 'orgfs.spaces':
        return {
          spaces: ['group-acme', 'group-design', 'group-beta'].map((org) => ({
            space_id: `space-${org}`,
            name: org,
            owner: org === 'group-beta' ? 'user:carol' : 'user:me',
            created_at: '2026-12-09T09:30:00Z',
          })),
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
      case 'orgfs.ls': {
        const space = String(params.spaceId);
        return {
          nodes: [
            node(space, 'designs', 'dir'),
            node(space, 'designs/a.md', 'doc'),
            node(space, 'designs/b.md', 'doc'),
            node(space, 'readme.md', 'doc'),
          ],
        };
      }
      case 'orgfs.trash':
        return { nodes: [] };
      default:
        return notServed(method);
    }
  });
}

async function openOrg(port: ReturnType<typeof backend>, route: GuiRoute = { page: 'org' }): Promise<HTMLElement> {
  await renderOrgShell(port);
  await waitFor(() => expect(port.calls.some((call) => call.method === 'org.list')).toBe(true));
  act(() => harnessShell().navigate(route));
  return waitFor(() => {
    const root = document.querySelector<HTMLElement>('[data-page="org"]');
    expect(root).not.toBeNull();
    return root!;
  });
}

function shellPage(): HTMLElement {
  return document.querySelector<HTMLElement>('[data-page="org"]')!.closest<HTMLElement>('.ui-shell-page')!;
}

function tabNames(): string[] {
  return within(shellPage()).getAllByRole('tab').map((tab) => tab.textContent ?? '');
}

function stat(label: string): HTMLElement {
  return within(shellPage()).getByText(label, { selector: '.org-stat__label' }).closest<HTMLElement>('.org-stat')!;
}

function detailHarness(loadOrgDetail: OrgGateway['loadOrgDetail']) {
  const orgs = ['group-a', 'group-b'].map((id): OrgSummary => ({
    id,
    name: id,
    kind: 'work',
    role: 'owner',
    lifecycle: 'active',
    ownerLabel: null,
    authorityDevice: null,
    deviceCount: 0,
    parentId: null,
    tailnetId: null,
  }));
  const source = {
    initial: { ...UNWIRED_SNAPSHOT, status: 'ready' as const, orgs },
    createGateway: () => ({ ...createUnwiredGateway(), loadOrgDetail }),
  };
  return renderHook(({ id }) => useViewedOrgDetail({ currentOrgId: null }, id), {
    initialProps: { id: 'group-a' },
    wrapper: ({ children }: { readonly children: ReactNode }) => <OrgDomainProvider source={source}>{children}</OrgDomainProvider>,
  });
}

describe('viewed organisation detail', () => {
  it('recovers an autoload source after the same-window connection returns', async () => {
    const refresh = vi.fn<OrgGateway['refresh']>().mockResolvedValue({ kind: 'failed', message: 'offline' });
    const source = {
      autoload: true,
      initial: { ...UNWIRED_SNAPSHOT, status: 'error' as const, readError: 'offline' },
      createGateway: () => ({ ...createUnwiredGateway(), refresh }),
    };
    render(<OrgDomainProvider source={source}><div /></OrgDomainProvider>);
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    refresh.mockClear();

    await act(async () => { window.dispatchEvent(new Event('online')); });

    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    expect(refresh).toHaveBeenCalledWith(null);
  });

  it('rechecks a failed member detail when the visible shell regains focus', async () => {
    const refresh = vi.fn<OrgGateway['refresh']>().mockResolvedValue({ kind: 'ok', value: undefined });
    const loadOrgDetail = vi.fn<OrgGateway['loadOrgDetail']>().mockResolvedValue({ kind: 'ok', value: undefined });
    const org: OrgSummary = {
      id: 'group-a', name: 'group-a', kind: 'work', role: 'member', lifecycle: 'active', ownerLabel: null,
      authorityDevice: null, deviceCount: 1, parentId: null, tailnetId: null, spaceId: 'space-a',
    };
    const source = {
      autoload: true,
      initial: {
        ...UNWIRED_SNAPSHOT,
        status: 'ready' as const,
        orgs: [org],
        details: {
          'group-a': {
            membersStatus: 'error' as const, people: null, agents: null, machines: null, spaces: null,
            files: {}, trash: {}, config: null, routes: null, stats: null, updatedAt: null,
          },
        },
      },
      createGateway: () => ({ ...createUnwiredGateway(), refresh, loadOrgDetail }),
    };
    render(<OrgDomainProvider source={source}><div /></OrgDomainProvider>);
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    await act(async () => { window.dispatchEvent(new Event('focus')); });
    await waitFor(() => expect(loadOrgDetail).toHaveBeenCalledWith('group-a', { requireApplied: true }));
  });

  it('keeps a cached members page unconfirmed until the current navigation refresh succeeds', async () => {
    let finish!: (result: OrgResult) => void;
    const refresh = vi.fn<OrgGateway['refresh']>().mockImplementation(() => new Promise<OrgResult>(resolve => { finish = resolve; }));
    const org: OrgSummary = {
      id: 'group-a', name: 'group-a', kind: 'work', role: 'member', lifecycle: 'active', ownerLabel: null,
      authorityDevice: null, deviceCount: 1, parentId: null, tailnetId: null, spaceId: 'space-a',
    };
    const detail: OrgDetail = {
      membersStatus: 'ready',
      people: [{ id: 'me', displayName: 'Me', account: 'user:me', role: 'member', source: 'orgfs', sync: 'synced', isMe: true, machineIds: [], agentIds: [] }],
      agents: [], machines: [], network: null, spaces: [], files: {}, trash: {}, filesStatus: 'ready', config: null, routes: null, stats: null, updatedAt: null,
    };
    const source = {
      initial: { ...UNWIRED_SNAPSHOT, status: 'ready' as const, orgs: [org], details: { 'group-a': detail } },
      createGateway: () => ({ ...createUnwiredGateway(), refresh }),
    };
    const hook = renderHook(() => useViewedOrgDetail({ currentOrgId: null }, 'group-a', 'members', 7), {
      wrapper: ({ children }: { readonly children: ReactNode }) => <OrgDomainProvider source={source}>{children}</OrgDomainProvider>,
    });
    expect(hook.result.current.membersReadStatus).toBe('loading');
    expect(refresh).toHaveBeenCalledWith('group-a', { requireApplied: true });
    await act(async () => finish({ kind: 'failed', message: 'refresh failed' }));
    await waitFor(() => expect(hook.result.current.membersReadStatus).toBe('error'));
    expect(hook.result.current.membersReadStatus).not.toBe('ready');
  });

  it('does not reuse a locally ready roster after the provider marks the detail read failed', async () => {
    const refresh = vi.fn<OrgGateway['refresh']>().mockResolvedValue({ kind: 'ok', value: undefined });
    const org: OrgSummary = {
      id: 'group-a', name: 'group-a', kind: 'work', role: 'member', lifecycle: 'active', ownerLabel: null,
      authorityDevice: null, deviceCount: 1, parentId: null, tailnetId: null, spaceId: 'space-a',
    };
    const detail: OrgDetail = {
      membersStatus: 'error',
      people: [{ id: 'me', displayName: 'Me', account: 'user:me', role: 'member', source: 'orgfs', sync: 'synced', isMe: true, machineIds: [], agentIds: [] }],
      agents: [], machines: [], network: null, spaces: [], files: {}, trash: {}, filesStatus: 'ready', config: null, routes: null, stats: null, updatedAt: null,
    };
    const source = {
      initial: { ...UNWIRED_SNAPSHOT, status: 'ready' as const, orgs: [org], details: { 'group-a': detail } },
      createGateway: () => ({ ...createUnwiredGateway(), refresh }),
    };
    const hook = renderHook(() => useViewedOrgDetail({ currentOrgId: null }, 'group-a', 'members', 9), {
      wrapper: ({ children }: { readonly children: ReactNode }) => <OrgDomainProvider source={source}>{children}</OrgDomainProvider>,
    });
    await waitFor(() => expect(hook.result.current.detailMembersStatus).toBe('error'));
    expect(hook.result.current.detailMembersStatus).toBe('error');
  });

  it('starts a fresh detail read when returning to an organisation whose read failed', async () => {
    const load = vi.fn<OrgGateway['loadOrgDetail']>().mockImplementation(async (id) => ({ kind: 'failed', message: id }));
    const hook = detailHarness(load);
    await waitFor(() => expect(hook.result.current.detailError).toBe('group-a'));
    hook.rerender({ id: 'group-b' });
    await waitFor(() => expect(hook.result.current.detailError).toBe('group-b'));
    hook.rerender({ id: 'group-a' });
    await waitFor(() => expect(hook.result.current.detailError).toBe('group-a'));
    expect(load.mock.calls).toEqual([
      ['group-a', { requireApplied: true }],
      ['group-b', { requireApplied: true }],
      ['group-a', { requireApplied: true }],
    ]);
  });

  it('ignores a failure from a read superseded by a retry', async () => {
    type DetailResult = Awaited<ReturnType<OrgGateway['loadOrgDetail']>>;
    let finishOld!: (result: DetailResult) => void;
    const old = new Promise<DetailResult>((resolve) => { finishOld = resolve; });
    const load = vi.fn<OrgGateway['loadOrgDetail']>()
      .mockReturnValueOnce(old)
      .mockResolvedValueOnce({ kind: 'ok', value: undefined });
    const hook = detailHarness(load);
    await act(async () => hook.result.current.retry());
    await act(async () => finishOld({ kind: 'failed', message: 'old failure' }));
    expect(load).toHaveBeenCalledTimes(2);
    expect(hook.result.current.detailError).toBeNull();
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function selfSeat(space_id: unknown) {
  return { space_id, user: 'user:me', mode: 'rw', added_by: 'user:me', added_at: '1' };
}

describe('member identities after joining', () => {
  const uidRef = 'u.00000000-0000-4000-8000-000000000002';

  function roster(identityError?: string, space = 'space-group-acme') {
    return {
      members: [selfSeat(space), { space_id: space, user: 'user:bob', mode: 'ro', added_by: 'user:me', added_at: '2',
        ...(!identityError ? { uidRef } : {}) }],
      identityError,
    };
  }

  async function openRoster(tab: 'overview' | 'members' = 'members', error = 'ROSTER_ROLLBACK') {
    let reply = (): unknown => roster(error);
    const port = backend({ 'orgfs.members': () => reply() });
    vi.useFakeTimers();
    await act(async () => { mountOrgShell(port); });
    await act(async () => { harnessShell().navigate({ page: 'org', orgId: 'group-acme', tab }); });
    const baseline = port.calls.length;
    return {
      respond: (next: () => unknown) => { reply = next; },
      reads: () => port.calls.slice(baseline).filter(call => call.method === 'orgfs.members'),
      calls: () => port.calls.slice(baseline),
    };
  }

  const advance = async (ms: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };
  const chat = () => screen.queryByRole('button', { name: '给 bob 发消息' });
  const manual = () => screen.getByRole('button', { name: '重新读取成员身份' });

  afterEach(() => { vi.useRealTimers(); });

  it.each(['overview', 'members'] as const)('recovers a lagging roster in %s without switching pages or sending', async tab => {
    const probe = await openRoster(tab);
    expect(screen.getByText(/身份名册版本不一致/)).toBeInTheDocument();
    expect(chat()).toBeNull();
    await advance(999);
    expect(probe.reads()).toHaveLength(0);
    await advance(1);
    expect(probe.reads()).toHaveLength(1);
    expect(chat()).toBeNull();
    probe.respond(() => roster());
    await advance(5_000);
    expect(chat()).toBeEnabled();
    expect(harnessRoute()?.page).toBe('org');
    await advance(120_000);
    expect(probe.calls()).toEqual(Array(2).fill({ method: 'orgfs.members', params: { spaceId: 'space-group-acme' } }));
    fireEvent.click(screen.getByRole('button', { name: '给 bob 发消息' }));
    expect(harnessRoute()).toEqual({ page: 'chat', targetUri: `user:${uidRef}`, orgId: 'group-acme' });
    expect(probe.calls().some(call => call.method === 'message.send')).toBe(false);
  });

  it('stops after four checks and retains manual recovery', async () => {
    const probe = await openRoster();
    await advance(180_000);
    expect(probe.reads()).toHaveLength(4);
    expect(chat()).toBeNull();
    probe.respond(() => roster());
    await act(async () => { fireEvent.click(manual()); });
    expect(chat()).toBeEnabled();
    expect(probe.reads()).toHaveLength(5);
  });

  it.each(['MEMBER_UNKNOWN', 'ROSTER_CHANGED', 'AUTHORITY_UNREACHABLE'])('does not poll after %s', async code => {
    const probe = await openRoster('members', code);
    await advance(100_000);
    expect(probe.reads()).toHaveLength(0);
    expect(chat()).toBeNull();
    expect(manual()).toBeEnabled();
  });

  it.each(['ROSTER_ROLLBACK', 'MEMBER_REVOKED'])('rejects a stale UID alongside %s', async identityError => {
    const probe = await openRoster();
    probe.respond(() => ({ ...roster(), identityError }));
    await advance(1_000);
    expect(probe.reads()).toHaveLength(1);
    expect(chat()).toBeNull();
    expect(manual()).toBeEnabled();
  });

  it('stops checking if the new response belongs to a different space', async () => {
    const probe = await openRoster();
    probe.respond(() => roster(undefined, 'space-group-beta'));
    await advance(1_000);
    await advance(120_000);
    expect(probe.reads()).toHaveLength(1);
    expect(chat()).toBeNull();
    expect(manual()).toBeEnabled();
  });

  it('never overlaps checks and discards an older success after a manual membership refusal', async () => {
    const probe = await openRoster();
    let release!: () => void;
    probe.respond(() => new Promise(resolve => { release = () => resolve(roster()); }));
    await advance(120_000);
    expect(probe.reads()).toHaveLength(1);
    probe.respond(() => roster('MEMBER_REVOKED'));
    await act(async () => { fireEvent.click(manual()); });
    await act(async () => { release(); });
    await advance(120_000);
    expect(probe.reads()).toHaveLength(2);
    expect(screen.getByText(/未接受当前成员资格/)).toBeInTheDocument();
    expect(chat()).toBeNull();
  });

  it('cancels a scheduled check when leaving the roster', async () => {
    const probe = await openRoster();
    await act(async () => { harnessShell().navigate({ page: 'org', orgId: 'group-acme', tab: 'invites' }); });
    await advance(120_000);
    expect(probe.reads()).toHaveLength(0);
  });

  it('stops on a failed check and keeps the manual read available', async () => {
    const probe = await openRoster();
    probe.respond(() => { throw domainError('IPC_TIMEOUT', 'orgfs.members'); });
    await advance(120_000);
    expect(probe.reads()).toHaveLength(1);
    expect(screen.getByText(/读取成员身份超时/)).toBeInTheDocument();
    expect(chat()).toBeNull();
    expect(manual()).toBeEnabled();
  });

  it('ignores an in-flight check when the user views another organisation', async () => {
    const probe = await openRoster();
    let release!: () => void;
    probe.respond(() => new Promise(resolve => { release = () => resolve(roster()); }));
    await advance(1_000);
    expect(probe.reads()).toHaveLength(1);
    probe.respond(() => roster('MEMBER_UNKNOWN', 'space-group-beta'));
    await act(async () => { harnessShell().navigate({ page: 'org', orgId: 'group-beta', tab: 'members' }); });
    const before = probe.reads().length;
    await act(async () => { release(); });
    await advance(120_000);
    expect(probe.reads()).toHaveLength(before);
    expect(screen.getByText(/未找到匹配的成员身份/)).toBeInTheDocument();
    expect(chat()).toBeNull();
  });
});

describe('organisation overview page', () => {
  it.each(['group-acme', 'group-design'])('reads new members when entering the roster of %s', async (orgId) => {
    const names = ['me'];
    const port = backend({
      'orgfs.members': (_, params) => ({
        members: names.map((name) => ({
          space_id: params.spaceId, user: `user:${name}`, mode: 'rw', added_by: 'user:me', added_at: '2026-12-09T09:30:00Z',
        })),
      }),
    });
    await openOrg(port, { page: 'org', orgId });
    await waitFor(() => expect(within(stat('成员')).getByText('1')).toBeTruthy());
    const count = () => port.calls.filter((call) => call.method === 'orgfs.members' && call.params.spaceId === `space-${orgId}`).length;
    const before = count();
    names.push('newcomer');
    fireEvent.click(within(shellPage()).getByRole('tab', { name: '成员' }));
    await within(shellPage()).findByText('newcomer');
    expect(count()).toBe(before + 1);
    names.pop();
    fireEvent.click(within(shellPage()).getByRole('tab', { name: '概览' }));
    await waitFor(() => expect(count()).toBe(before + 2));
    await waitFor(() => expect(within(stat('成员')).getByText('1')).toBeTruthy());
    expect(within(shellPage()).queryByText('newcomer')).toBeNull();
  });

  it('reads the current device directory when the owner opens machines after a second device joins', async () => {
    let joined = false;
    const port = backend({
      'org.network': (_, params) => {
        const org = String(params.org);
        const value = network(org);
        value.directory[org] = value.directory[org]!.slice(0, 1);
        if (joined) value.directory[org]!.push({ ...value.directory[org]![0]!, deviceId: 'dev-extra' });
        return value;
      },
      'org.list': () => ({ ...ORGS, orgs: ORGS.orgs.map((row) => ({ ...row, devices: joined && row.current ? 2 : 1 })) }),
    });
    await openOrg(port);
    await waitFor(() => expect(within(stat('机器在线')).getByText('1')).toBeTruthy());
    const before = port.calls.filter((call) => call.method === 'org.list').length;
    joined = true;
    fireEvent.click(within(shellPage()).getByRole('tab', { name: '机器' }));
    await within(shellPage()).findByText(/dev-extra/);
    expect(port.calls.filter((call) => call.method === 'org.list')).toHaveLength(before + 1);
    expect(port.calls.filter((call) => call.method === 'org.network').at(-1)?.params.org).toBe('group-acme');
  });

  it('rechecks the viewed organisation on explicit reselection without changing the daemon default', async () => {
    const port = backend();
    await openOrg(port);
    await within(shellPage()).findByText('bob');
    const before = port.calls.length;
    fireEvent.click(screen.getByRole('button', { name: '当前组织，点击切换' }));
    const switcher = screen.getByRole('group', { name: '切换组织' });
    fireEvent.click(within(switcher).getByRole('button', { name: 'acme' }));
    await waitFor(() => expect(port.calls.slice(before)).toContainEqual({
      method: 'orgfs.members', params: { spaceId: 'space-group-acme' },
    }));
    expect(port.calls.some((call) => call.method === 'org.use')).toBe(false);
    expect(port.calls.slice(before).filter((call) => call.method === 'org.list')).toHaveLength(1);
  });

  it('keeps the cached page visible and retries the list after a failed re-read', async () => {
    let fail = false;
    const port = backend({ 'org.list': () => {
      if (fail) throw domainError('INTERNAL', 'org.list', 'dispatched');
      return ORGS;
    } });
    await openOrg(port);
    const page = shellPage();
    await within(page).findByRole('tablist');
    const readsOnEntry = port.calls.filter((call) => call.method === 'org.list').length;
    fail = true;
    await act(async () => { await refreshOrgList(); });
    expect(within(page).getByText('组织读取失败')).toBeInTheDocument();
    expect(within(page).getByRole('tablist')).toBeInTheDocument();
    fail = false;
    fireEvent.click(within(page).getByRole('button', { name: '重新读取' }));
    await waitFor(() => expect(within(page).queryByText('组织读取失败')).toBeNull());
    expect(port.calls.filter((call) => call.method === 'org.list')).toHaveLength(readsOnEntry + 2);
  });

  it('shows the viewed organisation with stat cards, members and agents, and one back control', async () => {
    const uidRef = 'u.00000000-0000-4000-8000-000000000002';
    const port = backend({ 'orgfs.members': (_, params) => ({
      members: [
        { space_id: params.spaceId, user: 'user:me', mode: 'rw', added_by: 'user:me', added_at: '1' },
        { space_id: params.spaceId, user: 'user:bob', uidRef, mode: 'ro', added_by: 'user:me', added_at: '2' },
      ],
    }) });
    await openOrg(port);
    const page = shellPage();
    expect(await within(page).findByRole('heading', { level: 1, name: 'acme' })).toBeTruthy();
    expect(within(page).queryByText('组织 ID · group-acme')).toBeNull();
    expect(within(page).queryByText('OrgFS 空间 · /group-acme')).toBeNull();
    await within(page).findByText('bob');
    expect(tabNames()).toEqual(['概览', '成员', '子组织', '机器', '文件', '邀请']);
    expect(within(stat('成员')).getByText('2')).toBeTruthy();
    expect(within(stat('Agent')).getByText('2')).toBeTruthy();
    expect(within(stat('机器在线')).getByText('1')).toBeTruthy();
    expect(within(stat('子组织')).getByText('1')).toBeTruthy();
    expect(within(page).queryByRole('button', { name: '给 me 发消息' })).toBeNull();
    expect(within(page).getAllByRole('button', { name: /^(返回对话|返回)$/ })).toHaveLength(1);
    fireEvent.click(within(page).getByRole('button', { name: '给 bob 发消息' }));
    expect(harnessRoute()).toEqual({ page: 'chat', targetUri: `user:${uidRef}`, orgId: 'group-acme' });
  });

  it.each(['overview', 'members'] as const)('waits for the roster refresh before opening a member chat from %s', async (tab) => {
    let pending: Promise<typeof ORGS> | undefined;
    let release!: (value: typeof ORGS) => void;
    const uidRef = 'u.00000000-0000-4000-8000-000000000002';
    const port = backend({
      'org.list': () => pending ?? ORGS,
      'orgfs.members': (_, params) => ({
        members: [selfSeat(params.spaceId), { space_id: params.spaceId, user: 'user:bob', uidRef, mode: 'ro', added_by: 'user:me', added_at: '2' }],
      }),
    });
    await openOrg(port, { page: 'org', orgId: 'group-acme', tab });
    const action = () => screen.getByRole('button', { name: '给 bob 发消息' });
    await waitFor(() => expect(action()).toBeEnabled());
    pending = new Promise(resolve => { release = resolve; });
    let finished!: ReturnType<typeof refreshOrgList>;
    act(() => { finished = refreshOrgList(); });
    const before = port.calls.length;
    expect(action()).toBeDisabled();
    expect(action()).toHaveAttribute('aria-busy', 'true');
    fireEvent.click(action());
    expect(port.calls).toHaveLength(before);
    expect(harnessRoute()?.page).toBe('org');
    await act(async () => { release(ORGS); await finished; });
    await waitFor(() => expect(action()).toBeEnabled());
    expect(harnessRoute()?.page).toBe('org');
    fireEvent.click(action());
    expect(harnessRoute()).toEqual({ page: 'chat', targetUri: `user:${uidRef}`, orgId: 'group-acme' });
    expect(port.calls.some(call => call.method === 'message.send')).toBe(false);
  });

  it('F07.03 #3438 filters the organization roster and opens the verified profile without writing', async () => {
    const uidRef = 'u.00000000-0000-4000-8000-000000000002';
    const port = backend({ 'orgfs.members': async (_, params) => ({
      members: [
        selfSeat(params.spaceId),
        { space_id: params.spaceId, user: 'user:bob', uidRef, mode: 'ro', added_by: 'user:me', added_at: '2' },
        { space_id: params.spaceId, user: 'user:ann', mode: 'ro', added_by: 'user:me', added_at: '3' },
      ],
    }) });
    await openOrg(port, { page: 'org', tab: 'members' });
    const list = within(await screen.findByRole('tabpanel', { name: '成员' }));
    await list.findByText('bob');
    const search = list.getByRole('searchbox', { name: '搜索成员' });
    fireEvent.change(search, { target: { value: ' BOB ' } });
    expect(list.queryByText('ann')).toBeNull();
    fireEvent.click(list.getByText('bob'));
    const dialog = within(screen.getByRole('dialog', { name: 'bob' }));
    expect(dialog.getByText('acme')).toBeVisible();
    fireEvent.click(dialog.getByRole('button', { name: '发消息' }));
    expect(harnessRoute()).toEqual({ page: 'chat', targetUri: `user:${uidRef}`, orgId: 'group-acme' });
    expect(port.calls.some(call => ['message.send', 'conversations.post'].includes(call.method))).toBe(false);
  });

  it('shows one pending read, explains the roster failure and permits a fresh retry', async () => {
    let release: (() => void) | undefined;
    let pause = false;
    let verified = false;
    const port = backend({ 'orgfs.members': async (_, params) => {
      if (pause) await new Promise<void>(resolve => { release = resolve; });
      return {
        members: [selfSeat(params.spaceId), { space_id: params.spaceId, user: 'user:bob', mode: 'ro', added_by: 'user:me', added_at: '2',
          ...(verified ? { uidRef: 'u.ou_aaaaaaaaaaaaaaaa' } : {}) }],
        ...(!verified && pause ? { identityError: 'AUTHORITY_UNREACHABLE' } : {}),
      };
    } });
    await openOrg(port, { page: 'org', tab: 'members' });
    const reload = await screen.findByRole('button', { name: '重新读取成员身份' });
    const reads = () => port.calls.filter(c => c.method === 'orgfs.members').length;
    const before = reads();
    pause = true;
    fireEvent.click(reload);
    fireEvent.click(reload);
    expect(reload.getAttribute('aria-busy')).toBe('true');
    expect(reload.hasAttribute('disabled')).toBe(true);
    expect(screen.getByText('正在读取成员身份…')).toBeTruthy();
    await waitFor(() => expect(release).toBeDefined());
    expect(reads()).toBe(before + 1);
    await act(async () => release?.());
    expect(await screen.findByText(/未能从组织管理设备获取身份名册/)).toBeTruthy();
    expect(screen.getByText('成员身份尚未核验，暂时无法私聊')).toBeTruthy();
    pause = false;
    verified = true;
    fireEvent.click(screen.getByRole('button', { name: '重新读取成员身份' }));
    expect(await screen.findByRole('button', { name: '给 bob 发消息' })).toBeTruthy();
    expect(screen.queryByText(/未能从组织管理设备获取身份名册/)).toBeNull();
  });

  it('preserves a missing seat diagnosis and offers the verified join path without granting chat', async () => {
    const port = backend({ 'orgfs.members': (_, params) => ({
      members: [{ space_id: params.spaceId, user: 'user:bob', mode: 'ro', added_by: 'user:me', added_at: '2' }],
      identityError: 'MEMBER_UNKNOWN',
    }) });
    await openOrg(port, { page: 'org', tab: 'members' });
    fireEvent.click(await screen.findByRole('button', { name: '重新读取成员身份' }));
    const help = await screen.findByText(/未找到匹配的成员身份/);
    expect(help.textContent).toContain('账号核验邀请');
    expect(help.textContent).toContain('组织地址');
    expect(screen.queryByRole('button', { name: '给 bob 发消息' })).toBeNull();
    expect(port.calls.some(call => ['message.send', 'org.join', 'org.request'].includes(call.method))).toBe(false);
  });

  it('reports a member request timeout without enabling an unverified chat', async () => {
    let timeout = false;
    const port = backend({ 'orgfs.members': (method, params) => {
      if (timeout) throw domainError('IPC_TIMEOUT', method);
      return { members: [{ space_id: params.spaceId, user: 'user:bob', mode: 'ro', added_by: 'user:me', added_at: '2' }] };
    } });
    await openOrg(port, { page: 'org', tab: 'members' });
    const reload = await screen.findByRole('button', { name: '重新读取成员身份' });
    timeout = true;
    fireEvent.click(reload);
    expect(await screen.findByText(/读取成员身份超时/)).toBeTruthy();
    expect(screen.queryByText(/账号核验邀请/)).toBeNull();
    expect(screen.getByRole('button', { name: '重新读取成员身份' }).hasAttribute('disabled')).toBe(false);
    expect(screen.queryByRole('button', { name: '给 bob 发消息' })).toBeNull();
  });

  it.each(['overview', 'members'] as const)('rechecks a member from %s only on request', async tab => {
    let verified = false;
    const port = backend({ 'orgfs.members': (_, params) => ({
      members: [selfSeat(params.spaceId), { space_id: params.spaceId, user: 'user:bob', mode: 'ro', added_by: 'user:me', added_at: '2',
        ...(verified ? { uidRef: 'u.ou_aaaaaaaaaaaaaaaa' } : {}) }],
    }) });
    await openOrg(port, { page: 'org', tab });
    const reload = await screen.findByRole('button', { name: '重新读取成员身份' });
    expect(screen.getByText(/联系组织所有者/)).toBeTruthy();
    fireEvent.click(reload);
    expect(await screen.findByText(/重新读取不能核验账号/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: '给 bob 发消息' })).toBeNull();
    verified = true;
    fireEvent.click(screen.getByRole('button', { name: '重新读取成员身份' }));
    expect(await screen.findByRole('button', { name: '给 bob 发消息' })).toBeTruthy();
    expect(screen.queryByText('重新读取成员身份')).toBeNull();
    expect(harnessRoute()?.page).toBe('org');
    expect(port.calls.some(call => call.method === 'message.send')).toBe(false);
  });

  it.each([undefined, 'bob', 'u.bob', 'user:u.ou_aaaaaaaaaaaaaaaa'])(
    'keeps an unverified seat on the roster and explains the unavailable chat before interaction (%s)', async uidRef => {
      const user = 'user:u.ou_aaaaaaaaaaaaaaaa';
      const port = backend({ 'orgfs.members': (_, params) => ({
        members: [selfSeat(params.spaceId), { space_id: params.spaceId, user, uidRef, mode: 'ro', added_by: 'user:me', added_at: '2' }],
      }) });
      await openOrg(port, { page: 'org', tab: 'members' });
      expect(await screen.findByText('成员身份尚未核验，暂时无法私聊')).toBeTruthy();
      expect(screen.queryByRole('button', { name: '给 u.ou_aaaaaaaaaaaaaaaa 发消息' })).toBeNull();
      expect(harnessRoute()?.page).toBe('org');
      expect(port.calls.some(call => call.method === 'message.send')).toBe(false);
    },
  );

  it('shows — and 状态未确认 for a source that failed, and hides the tab that needs it', async () => {
    const port = backend({ 'org.network': (method) => { throw domainError('ORG_NETWORK_FAILED', method); } });
    await openOrg(port);
    await within(shellPage()).findByRole('tablist');
    const machines = stat('机器在线');
    expect(within(machines).getByText('—')).toBeTruthy();
    expect(within(machines).getByText('状态未确认')).toBeTruthy();
    expect(tabNames()).not.toContain('机器');
    expect(tabNames()).not.toContain('拓扑');
  });

  it('offers no write entry to a member and explains invitations', async () => {
    const port = backend();
    await openOrg(port, { page: 'org', orgId: 'group-beta' });
    const page = shellPage();
    await within(page).findByRole('heading', { level: 1, name: 'beta' });
    await waitFor(() => expect(port.calls).toContainEqual({ method: 'orgfs.members', params: { spaceId: 'space-group-beta' } }));
    expect(within(page).queryByRole('button', { name: '邀请成员' })).toBeNull();
    fireEvent.click(within(page).getByRole('tab', { name: '成员' }));
    expect(within(page).queryByRole('button', { name: '编辑组织' })).toBeNull();
    fireEvent.click(within(page).getByRole('tab', { name: '邀请' }));
    expect(within(page).getByText('只有所有者可以邀请成员')).toBeTruthy();
    expect(within(page).queryByRole('button', { name: '管理入组申请' })).toBeNull();
    expect(within(page).queryByRole('button', { name: '生成邀请链接' })).toBeNull();
  });

  it('points a sub-organisation machines tab at its root organisation', async () => {
    const port = backend();
    await openOrg(port, { page: 'org', orgId: 'group-design', tab: 'machines' });
    const page = shellPage();
    expect(within(page).queryByText('组织 ID · group-design')).toBeNull();
    expect(await within(page).findByText('设备在根组织 acme 管理')).toBeTruthy();
    fireEvent.click(within(page).getByRole('button', { name: '查看 acme 的机器' }));
    expect(harnessRoute()).toEqual({ page: 'org', orgId: 'group-acme', tab: 'machines' });
  });

  it('lists joined sub-organisations and opens one', async () => {
    const port = backend();
    await openOrg(port, { page: 'org', tab: 'sub-orgs' });
    const page = shellPage();
    const row = await within(page).findByRole('button', { name: /design/ });
    expect(within(row).getByText('负责人 我 · a.research')).toBeTruthy();
    fireEvent.click(row);
    expect(harnessRoute()).toEqual({ page: 'org', orgId: 'group-design' });
  });

  it('lists files read-only: one row per space and top-level folder', async () => {
    const port = backend();
    await openOrg(port, { page: 'org', tab: 'files' });
    const page = shellPage();
    expect(await within(page).findByText('/acme')).toBeTruthy();
    expect(within(page).getByText('3 份文档')).toBeTruthy();
    expect(within(page).getByText('/acme/designs')).toBeTruthy();
    expect(within(page).getByText('2 份文档')).toBeTruthy();
    const panel = page.querySelector<HTMLElement>('[data-org-section="files"]')!;
    expect(within(panel).queryAllByRole('button')).toHaveLength(0);
  });

  it('separates a private invite from managing reusable requests for the displayed organization', async () => {
    const port = backend();
    await openOrg(port, { page: 'org', orgId: 'group-design', tab: 'invites' });
    const page = within(shellPage());
    expect(await page.findByRole('button', { name: '生成邀请链接' })).toBeEnabled();
    expect(page.getByText(/单人邀请/)).toHaveTextContent('只能使用一次');
    expect(page.getByText(/多人申请/)).toHaveTextContent('同一个组织地址');
    fireEvent.click(page.getByRole('button', { name: '管理入组申请' }));
    await waitFor(() => expect(harnessRoute()).toMatchObject({ page: 'org-manage', orgId: 'group-design' }));
    expect(await screen.findByRole('button', { name: '显示组织地址' })).toBeInTheDocument();
    expect(port.calls.filter(({ method }) => ['org.invite', 'org.address', 'org.request_policy.set'].includes(method))).toEqual([]);
  });

  it('issues one verified invite without entering the recipient name and removes the link when closed', async () => {
    const link = 'mobe://join#v4.test-credential';
    const writeText = vi.fn().mockRejectedValueOnce(new Error()).mockResolvedValue(undefined);
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    const port = backend({ 'org.invite': () => verifiedInvite(link) });
    await openOrg(port, { page: 'org', tab: 'invites' });
    const card = await screen.findByRole('region', { name: /邀请成员加入/ });
    expect(within(card).queryByRole('textbox')).toBeNull();
    expect(within(card).queryByRole('switch', { name: '兼容旧版客户端' })).toBeNull();
    expect(card).toHaveTextContent('每台设备需要一条新邀请');
    expect(card).toHaveTextContent('对方需要 mobe 0.5.7 或更新版本');
    expect(card).toHaveTextContent('登录后选择「用邀请链接加入」，粘贴链接');
    expect(card).toHaveTextContent('已有成员换设备时，组织需要核实原账号');
    expect(card).toHaveTextContent('请保持管理设备在线');
    expect(port.calls.filter((call) => call.method === 'org.invite')).toEqual([]);
    fireEvent.click(within(card).getByRole('button', { name: '生成邀请链接' }));
    const receipt = await screen.findByRole('group', { name: '邀请链接已生成' });
    expect(within(receipt).getByText(link)).toBeInTheDocument();
    expect(card).toHaveTextContent('邀请成员加入 acme');
    expect(receipt).toHaveTextContent('有效期');
    const copy = within(receipt).getByRole('button', { name: '复制链接' });
    fireEvent.click(copy);
    expect(await within(receipt).findByText(/复制失败/)).toBeVisible();
    fireEvent.click(copy);
    expect(await within(receipt).findByText(/已复制邀请链接/)).toBeVisible();
    expect(writeText.mock.calls).toEqual([[link], [link]]);
    expect(port.calls.filter((call) => call.method === 'org.invite')).toEqual([
      { method: 'org.invite', params: { org: 'group-acme', verifyAccount: true } },
    ]);
    fireEvent.click(within(receipt).getAllByRole('button', { name: '关闭' }).at(-1)!);
    expect(screen.queryByText(link)).toBeNull();
    expect(window.location.href).not.toContain('test-credential');
    expect(JSON.stringify([localStorage, sessionStorage])).not.toContain('test-credential');
  });

  it('removes expired credentials and requires explicit regeneration even if the expiry timer was delayed', async () => {
    const link = 'mobe://join#v4.test-credential';
    const writeText = vi.fn();
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    const port = backend({ 'org.invite': () => verifiedInvite(link) });
    await openOrg(port, { page: 'org', tab: 'invites' });
    fireEvent.click(await screen.findByRole('button', { name: '生成邀请链接' }));
    const copy = await screen.findByRole('button', { name: '复制链接' });
    vi.spyOn(Date, 'now').mockReturnValue(Date.now() + 61_000);
    fireEvent.click(copy);
    expect(writeText).not.toHaveBeenCalled();
    expect(screen.queryByText(link)).toBeNull();
    expect(await screen.findByText(/已过期.*重新生成/)).toBeVisible();
    expect(screen.getByRole('button', { name: '生成邀请链接' })).toBeEnabled();
    expect(port.calls.filter(call => call.method === 'org.invite')).toHaveLength(1);
  });

  it('discards a delayed receipt after leaving the invitation tab', async () => {
    let finish!: (value: ReturnType<typeof verifiedInvite>) => void;
    const waiting = new Promise<ReturnType<typeof verifiedInvite>>(resolve => { finish = resolve; });
    const port = backend({ 'org.invite': () => waiting });
    await openOrg(port, { page: 'org', tab: 'invites' });
    const submit = await screen.findByRole('button', { name: '生成邀请链接' });
    fireEvent.click(submit);
    expect(submit).toBeDisabled();
    await waitFor(() => expect(port.calls.filter(call => call.method === 'org.invite')).toHaveLength(1));
    fireEvent.click(screen.getByRole('tab', { name: '成员' }));
    await screen.findByRole('tab', { name: '成员', selected: true });
    fireEvent.click(screen.getByRole('tab', { name: '邀请' }));
    await screen.findByRole('region', { name: /邀请成员加入/ });
    const link = 'mobe://join#v4.test-credential';
    await act(async () => { finish(verifiedInvite(link)); await waiting; });
    expect(screen.queryByText(link)).toBeNull();
    expect(screen.queryByRole('button', { name: '复制链接' })).toBeNull();
    expect(port.calls.filter(call => call.method === 'org.invite')).toHaveLength(1);
  });

  it.each([
    ['MEMBERSHIP_NOT_INITIALIZED', 'dispatched', 500, '组织网络尚未就绪', '请检查本机网络连接，确认管理设备在线'],
    ['ORG_MAILBOX_LIMIT_REACHED', 'dispatched', 409, '账号的邀请和申请信箱已达上限', '删除不再使用的组织'],
    ['RATE_LIMITED', 'dispatched', 429, '已达到数量限制', '请等待一段时间'],
    ['ORG_ACTION_NOT_AUTHORIZED', 'dispatched', 403, '只有组织所有者', '请换到管理设备'],
    ['IDENTITY_UNBOUND', 'dispatched', 401, '邀请链接未生成', '请先登录'],
    ['DAEMON_RESTORING', 'not-dispatched', 503, '本机服务正在恢复', '请等待恢复完成'],
    ['DAEMON_UNAVAILABLE', 'not-dispatched', 503, '无法连接本机服务', '请确认 mobe 正在运行'],
    ['HTTP_NOT_READY', 'not-dispatched', 503, '邀请功能尚未就绪', '请确认已登录'],
  ] as const)('offers manual invite recovery for %s without sending another request', async (code, dispatch, status, reason, check) => {
    const link = 'mobe://join#v4.test-credential';
    let ready = false;
    const port = backend({ 'org.invite': () => {
      if (!ready) throw inviteFailure(code, dispatch, status);
      return verifiedInvite(link);
    } });
    await openOrg(port, { page: 'org', tab: 'invites' });
    const card = await screen.findByRole('region', { name: /邀请成员加入/ });
    const submit = within(card).getByRole('button', { name: '生成邀请链接' });
    fireEvent.click(submit);
    const alert = await within(card).findByRole('alert');
    expect(alert).toHaveTextContent(reason);
    expect(alert).toHaveTextContent(check);
    expect(alert).toHaveTextContent('再点「生成邀请链接」');
    if (code === 'ORG_MAILBOX_LIMIT_REACHED') {
      expect(alert).toHaveTextContent('释放名额后');
      expect(port.calls.filter(call => call.method === 'org.request_policy.set')).toHaveLength(0);
    }
    expect(screen.queryByText(link)).toBeNull();
    expect(submit).toBeEnabled();
    const invite = { method: 'org.invite', params: { org: 'group-acme', verifyAccount: true } };
    expect(port.calls.filter(call => call.method === 'org.invite')).toEqual([invite]);
    ready = true;
    fireEvent.click(submit);
    const receipt = await screen.findByRole('group', { name: '邀请链接已生成' });
    expect(within(receipt).getByText(link)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(port.calls.filter(call => call.method === 'org.invite')).toEqual([invite, invite]);
  });

  it.each([
    ['IPC_TIMEOUT', 'unknown', 504, '结果未知', false],
    ['ORG_ACTOR_TIMEOUT', 'dispatched', 504, '结果未知', false],
    ['MEMBERSHIP_SIDECAR_TIMEOUT', 'dispatched', 500, '结果未知', false],
    ['AUTHORITY_REQUIRED', 'dispatched', 500, '只有组织的管理设备能生成邀请', true],
  ] as const)('withholds network invite recovery for %s with %s dispatch', async (code, dispatch, status, message, retry) => {
    const port = backend({ 'org.invite': () => { throw inviteFailure(code, dispatch, status); } });
    await openOrg(port, { page: 'org', tab: 'invites' });
    const card = await screen.findByRole('region', { name: /邀请成员加入/ });
    fireEvent.click(within(card).getByRole('button', { name: '生成邀请链接' }));
    const alert = await within(card).findByRole('alert');
    expect(alert).toHaveTextContent(message);
    expect(alert).not.toHaveTextContent('再点');
    const generate = within(card).queryByRole('button', { name: '生成邀请链接' });
    if (retry) expect(generate).toBeEnabled();
    else {
      expect(generate).toBeNull();
      expect(within(card).queryByRole('button', { name: '取消' })).toBeNull();
      expect(within(card).getAllByRole('button', { name: '关闭' }).length).toBeGreaterThan(0);
    }
    expect(port.calls.filter(call => call.method === 'org.invite')).toHaveLength(1);
  });

  it('never shows an unverified receipt from a legacy daemon', async () => {
    const port = backend({ 'org.invite': () => ({
      org: 'group-acme', spaceId: 'space-acme', aclSpaceId: 'acl-acme',
      link: 'mobe://join#v3.old', deepLink: 'mobe://join#v3.old', invite: 'mobe-invite:v3:old',
      command: 'mobe org join v3.old', expiresAt: '2026-12-09T16:30:00Z',
    }) });
    await openOrg(port, { page: 'org', tab: 'invites' });
    const card = await screen.findByRole('region', { name: /邀请成员加入/ });
    expect(within(card).queryByRole('switch')).toBeNull();
    fireEvent.click(within(card).getByRole('button', { name: '生成邀请链接' }));
    expect(await within(card).findByRole('alert')).toBeInTheDocument();
    expect(screen.queryByText('mobe://join#v3.old')).toBeNull();
    expect(port.calls.filter((call) => call.method === 'org.invite')).toEqual([
      { method: 'org.invite', params: { org: 'group-acme', verifyAccount: true } },
    ]);
  });

  it('shows an empty state with join-or-create when there is no organisation', async () => {
    const port = backend({ 'org.list': () => orgList([]) });
    const root = await openOrg(port);
    expect(await within(root).findByText('先加入或创建一个组织，才能邀请成员')).toBeTruthy();
    fireEvent.click(within(root).getByRole('button', { name: '加入或创建组织' }));
    expect(await screen.findByRole('dialog', { name: '加入或创建组织' })).toBeTruthy();
  });
});
