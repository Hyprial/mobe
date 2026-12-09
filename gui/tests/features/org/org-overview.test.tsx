/**
 * 组织概览页（P3-plan §1.3、§1.6、§6.1）：真实外壳 + 产品 org 路由模块，数据经 createOrgLiveSource 与生成客户端。
 * 断言页签按数据出现、统计卡未知显示「—」、所有者才有写入口、子组织机器页签只给根组织入口、
 * 文件页签只读、邀请对话框（账号字段、短链优先、有效期）。
 */
import type { ReactNode } from 'react';
import { act, fireEvent, renderHook, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createUnwiredGateway, OrgDomainProvider, UNWIRED_SNAPSHOT, useViewedOrgDetail, type OrgGateway, type OrgSummary } from '../../../src/features/org';
import type { GuiRoute } from '../../../src/state/routes';
import {
  agentTarget,
  domainError,
  harnessRoute,
  harnessShell,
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

const INVITE = {
  org: 'group-acme',
  spaceId: 'space-group-acme',
  aclSpaceId: 'space-group-acme-acl',
  user: 'bob',
  link: 'join-long-link-value',
  deepLink: 'join-deep-link-value',
  command: 'mobe org join join-long-link-value',
  invite: 'mobe-invite:v2:value',
  expiresAt: '2026-12-09T10:30:00Z',
  member: { spaceId: 'space-group-acme', user: 'bob', mode: 'ro' },
  aclMember: { spaceId: 'space-group-acme-acl', user: 'bob', mode: 'ro' },
  short: 'join-short-link-value',
};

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
      case 'org.invite':
        return INVITE;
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
  it('starts a fresh detail read when returning to an organisation whose read failed', async () => {
    const load = vi.fn<OrgGateway['loadOrgDetail']>().mockImplementation(async (id) => ({ kind: 'failed', message: id }));
    const hook = detailHarness(load);
    await waitFor(() => expect(hook.result.current.detailError).toBe('group-a'));
    hook.rerender({ id: 'group-b' });
    await waitFor(() => expect(hook.result.current.detailError).toBe('group-b'));
    hook.rerender({ id: 'group-a' });
    await waitFor(() => expect(hook.result.current.detailError).toBe('group-a'));
    expect(load.mock.calls).toEqual([['group-a'], ['group-b'], ['group-a']]);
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
});

describe('organisation overview page', () => {
  it('keeps the cached page visible and retries the list after a failed re-read', async () => {
    let fail = false;
    const port = backend({ 'org.list': () => {
      if (fail) throw domainError('INTERNAL', 'org.list', 'dispatched');
      return ORGS;
    } });
    await openOrg(port);
    const page = shellPage();
    await within(page).findByRole('tablist');
    fail = true;
    await act(async () => { await refreshOrgList(); });
    expect(within(page).getByText('组织读取失败')).toBeInTheDocument();
    expect(within(page).getByRole('tablist')).toBeInTheDocument();
    fail = false;
    fireEvent.click(within(page).getByRole('button', { name: '重新读取' }));
    await waitFor(() => expect(within(page).queryByText('组织读取失败')).toBeNull());
    expect(port.calls.filter((call) => call.method === 'org.list')).toHaveLength(3);
  });

  it('shows the viewed organisation with stat cards, members and agents, and one back control', async () => {
    const port = backend();
    await openOrg(port);
    const page = shellPage();
    expect(await within(page).findByRole('heading', { level: 1, name: 'acme' })).toBeTruthy();
    expect(within(page).getByText('OrgFS 空间 · /group-acme')).toBeTruthy();
    await within(page).findByText('bob');
    expect(tabNames()).toEqual(['概览', '成员', '子组织', '机器', '文件', '邀请']);
    expect(within(stat('成员')).getByText('2')).toBeTruthy();
    expect(within(stat('Agent')).getByText('2')).toBeTruthy();
    expect(within(stat('机器在线')).getByText('1')).toBeTruthy();
    expect(within(stat('子组织')).getByText('1')).toBeTruthy();
    expect(within(page).queryByRole('button', { name: '给 me 发消息' })).toBeNull();
    expect(within(page).getAllByRole('button', { name: /^(返回对话|返回)$/ })).toHaveLength(1);
    fireEvent.click(within(page).getByRole('button', { name: '给 bob 发消息' }));
    expect(harnessRoute()).toEqual({ page: 'chat', targetUri: 'user:bob' });
  });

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
    expect(within(page).queryByRole('button', { name: '生成邀请链接' })).toBeNull();
  });

  it('points a sub-organisation machines tab at its root organisation', async () => {
    const port = backend();
    await openOrg(port, { page: 'org', orgId: 'group-design', tab: 'machines' });
    const page = shellPage();
    expect(await within(page).findByText('OrgFS 空间 · /group-design')).toBeTruthy();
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
    expect(await within(page).findByText('/group-acme')).toBeTruthy();
    expect(within(page).getByText('3 份文档')).toBeTruthy();
    expect(within(page).getByText('/group-acme/designs')).toBeTruthy();
    expect(within(page).getByText('2 份文档')).toBeTruthy();
    const panel = page.querySelector<HTMLElement>('[data-org-section="files"]')!;
    expect(within(panel).queryAllByRole('button')).toHaveLength(0);
  });

  it('generates an invitation for an account and shows the short link first with its expiry', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    const port = backend();
    await openOrg(port);
    const page = shellPage();
    await within(page).findByText('bob');
    fireEvent.click(within(page).getByRole('button', { name: '邀请成员' }));
    expect(harnessRoute()).toEqual({ page: 'org', tab: 'invites' });
    fireEvent.click(await within(shellPage()).findByRole('button', { name: '生成邀请链接' }));
    const dialog = await screen.findByRole('dialog', { name: '邀请成员加入 acme' });
    fireEvent.click(within(dialog).getByRole('button', { name: '生成邀请链接' }));
    expect(within(dialog).getByText('请填写成员账号')).toBeTruthy();
    expect(port.calls.some((call) => call.method === 'org.invite')).toBe(false);
    fireEvent.change(within(dialog).getByRole('textbox', { name: '对方账号' }), { target: { value: ' bob ' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '生成邀请链接' }));
    const result = await screen.findByRole('dialog', { name: '邀请链接已生成' });
    expect(port.calls).toContainEqual({ method: 'org.invite', params: { org: 'group-acme', user: 'bob' } });
    const text = result.textContent ?? '';
    expect(text.indexOf('join-short-link-value')).toBeGreaterThanOrEqual(0);
    expect(text.indexOf('join-short-link-value')).toBeLessThan(text.indexOf('join-long-link-value'));
    expect(text).toMatch(/1 小时内有效（\d{2}:\d{2} 前）/);
    fireEvent.click(within(result).getByRole('button', { name: '复制链接' }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('join-short-link-value'));
    expect(window.location.href).not.toContain('join-');
    expect(JSON.stringify({ ...window.localStorage })).not.toContain('join-');
  });

  it('keeps the account after a failed invitation and shows why', async () => {
    const port = backend({ 'org.invite': (method) => { throw domainError('ORG_INVITE_DENIED', method); } });
    await openOrg(port, { page: 'org', tab: 'invites' });
    fireEvent.click(await within(shellPage()).findByRole('button', { name: '生成邀请链接' }));
    const dialog = await screen.findByRole('dialog', { name: '邀请成员加入 acme' });
    fireEvent.change(within(dialog).getByRole('textbox', { name: '对方账号' }), { target: { value: 'bob' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '生成邀请链接' }));
    expect(await within(dialog).findByRole('alert')).toBeTruthy();
    expect((within(dialog).getByRole('textbox', { name: '对方账号' }) as HTMLInputElement).value).toBe('bob');
    expect(screen.queryByRole('dialog', { name: '邀请链接已生成' })).toBeNull();
  });

  it('shows an empty state with join-or-create when there is no organisation', async () => {
    const port = backend({ 'org.list': () => orgList([]) });
    const root = await openOrg(port);
    expect(await within(root).findByText('先加入或创建一个组织，才能邀请成员')).toBeTruthy();
    fireEvent.click(within(root).getByRole('button', { name: '加入或创建组织' }));
    expect(await screen.findByRole('dialog', { name: '加入或创建组织' })).toBeTruthy();
  });
});
