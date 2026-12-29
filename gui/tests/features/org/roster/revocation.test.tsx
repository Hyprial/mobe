import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { GuiRoute } from '../../../../src/state/routes';
import {
  domainError, harnessShell, notServed, orgList, orgPortDouble, refreshOrgList, renderOrgShell,
} from '../../../support/org/shell-harness';

const primary = 'group-acme';
const secondary = 'group-design';
const members: GuiRoute = { page: 'org', orgId: primary, tab: 'members' };

function setup(role: 'owner' | 'member' = 'owner') {
  const state = { failure: '', peer: 'bob', selfUid: 'u.ou_aaaaaaaaaaaaaaaa', delay: undefined as Promise<void> | undefined };
  const port = orgPortDouble(async (method, params) => {
    switch (method) {
      case 'org.list':
        return orgList([{ org: primary, role, current: true }, { org: secondary, role }]);
      case 'targets':
        return { targets: [] };
      case 'hosts':
        return { hosts: [] };
      case 'org.network':
        return {
          orgs: [params.org], unavailableOrgs: [], dataProblems: [],
          paneStatus: { directory: { available: true }, mappedPeers: { available: false }, sidecar: { available: false } },
          directory: { [String(params.org)]: [{ deviceId: 'dev-a', owner: 'user:me', presence: 'online', updatedAt: '1' }] },
          self: { deviceId: 'dev-a', owner: 'user:me' },
        };
      case 'orgfs.spaces':
        return { spaces: [primary, secondary].map(org => ({
          space_id: `space-${org}`, name: org, owner: role === 'owner' ? 'user:me' : 'user:bob', created_at: '1',
        })) };
      case 'orgfs.status':
        return { space_id: params.spaceId };
      case 'orgfs.ls':
        return { nodes: [] };
      case 'org.invite': {
        const link = 'mobe://join#v4.test-only';
        return {
          org: primary, spaceId: 'space-group-acme', aclSpaceId: 'acl-acme', link, deepLink: link,
          invite: 'mobe-invite:v4:test-only', command: `mobe org join '${link}'`,
          expiresAt: new Date(Date.now() + 60_000).toISOString(),
        };
      }
      case 'orgfs.members': {
        const { failure, peer, delay } = state;
        if (delay) await delay;
        if (failure === 'ORG_ACTION_NOT_AUTHORIZED' || failure === 'SERVICE_UNAVAILABLE') {
          throw domainError(failure, method, 'dispatched');
        }
        return {
          ...(failure ? { identityError: failure } : {}),
          members: ['me', peer].map((user, index) => ({
            space_id: params.spaceId, user: `user:${user}`, mode: 'rw', added_by: 'user:me', added_at: '1',
            uidRef: index ? 'u.ou_bbbbbbbbbbbbbbbb' : state.selfUid,
          })),
        };
      }
      default:
        return notServed(method);
    }
  });
  const reads = () => port.calls.filter(call => call.method === 'orgfs.members');
  const open = async (route: GuiRoute = members) => {
    await renderOrgShell(port);
    await act(async () => { harnessShell().navigate(route); });
    return within(screen.getByRole('main'));
  };
  return { state, port, open, reads };
}

async function signal(event: 'focus' | 'visibilitychange' | 'online') {
  await act(async () => { (event === 'visibilitychange' ? document : window).dispatchEvent(new Event(event)); });
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('membership loss in the original organisation window', () => {
  it.each(['before render', 'after render'])('retires the old child delete preview on revocation %s', async timing => {
    const { open, state, port } = setup();
    const original = port.handler;
    port.handler = (method, params) => {
      if (method === 'org.list') return orgList([
        { org: primary, role: 'owner' }, { org: secondary, role: 'owner', parent: primary, current: true },
      ]);
      if (method === 'org.delete') return params.confirmed
        ? { phase: 'complete', operationId: 'delete-child' }
        : { phase: 'pending-confirmation', operationId: 'delete-child', deviceIds: ['dev-a'],
          authorityDeviceId: 'dev-a', irreversible: true };
      return original(method, params);
    };
    const page = await open({ page: 'org-manage', orgId: primary, tab: 'sub-orgs' });
    fireEvent.click(await page.findByRole('button', { name: /^design/ }));
    fireEvent.click(page.getByRole('button', { name: '删除子组织' }));
    const dialog = await screen.findByRole('dialog', { name: '删除子组织 design' });
    fireEvent.change(await within(dialog).findByLabelText(/输入子组织名确认/), { target: { value: 'design' } });
    const confirm = within(dialog).getByRole('button', { name: '确认删除' });
    await act(async () => { await refreshOrgList(); });
    expect(confirm).toBeVisible();
    expect(confirm).toBeEnabled();
    state.failure = 'MEMBER_REVOKED';
    await act(async () => {
      await refreshOrgList();
      if (timing === 'before render') confirm.click();
    });
    expect.soft(dialog).not.toBeInTheDocument();
    if (timing === 'after render') await act(async () => { confirm.click(); });
    expect(port.calls.filter(call => call.method === 'org.delete').map(call => call.params)).toEqual([{ org: secondary }]);
    expect(page.getByRole('button', { name: '新建子组织' })).toBeEnabled();
    expect(page.getByRole('complementary', { name: '子组织 design' })).toBeVisible();
    expect(page.queryByRole('button', { name: '删除子组织' })).toBeNull();
    state.failure = '';
    await act(async () => { await refreshOrgList(); });
    expect(page.getByRole('button', { name: '删除子组织' })).toBeEnabled();
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it.each(['member', 'owner'] as const)('hides all data and actions for an active %s after a focus refusal', async role => {
    const { open, state, port } = setup(role);
    const page = await open();
    expect(await page.findByText('bob')).toBeVisible();
    const before = port.calls.length;
    state.failure = 'MEMBER_REVOKED';
    await signal('focus');
    expect(port.calls.slice(before)).toEqual([{ method: 'orgfs.members', params: { spaceId: 'space-group-acme' } }]);
    expect(page.getByText(/未接受当前成员资格/)).toBeVisible();
    expect(page.queryByText('bob')).toBeNull();
    expect(page.queryByRole('button', { name: /编辑组织|邀请成员|发消息/ })).toBeNull();
    expect(page.queryByRole('tab', { name: /机器|文件|子组织|邀请/ })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '当前组织，点击切换' }));
    expect(screen.queryByRole('button', { name: /^(?:组织名册 · |查看 |管理 )acme$/ })).toBeNull();
    expect(screen.getByRole('button', { name: `${role === 'owner' ? '管理' : '查看'} design` })).toBeVisible();
  });

  it.each(['basics', 'sub-orgs'] as const)('retires a still-listed owner’s %s controls and open dialog', async tab => {
    const { open, state, port } = setup();
    const page = await open({ page: 'org-manage', orgId: primary, tab });
    if (tab === 'sub-orgs') {
      fireEvent.click(await page.findByRole('button', { name: '新建子组织' }));
      await screen.findByRole('dialog', { name: '在 acme 下新建子组织' });
    } else {
      fireEvent.click(await page.findByRole('button', { name: '编辑名称' }));
      expect(page.getByRole('button', { name: '保存名称' })).toBeVisible();
    }
    state.failure = 'ORG_ACTION_NOT_AUTHORIZED';
    await act(async () => { await refreshOrgList(); });
    expect(page.queryAllByRole('button', { name: /新建子组织|保存名称|删除组织|显示组织地址/ })).toHaveLength(0);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(page.getByRole('button', { name: '重新读取' })).toBeVisible();
    state.failure = '';
    await act(async () => { fireEvent.click(page.getByRole('button', { name: '重新读取' })); });
    expect(page.getByRole('button', { name: tab === 'basics' ? '编辑名称' : '新建子组织' })).toBeVisible();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(port.calls.some(call => ['org.create', 'org.rename', 'org.delete'].includes(call.method))).toBe(false);
  });

  it('keeps the refusal through a failed reread and accepts only the restored roster', async () => {
    const { open, state } = setup();
    const page = await open();
    await page.findByText('bob');
    state.failure = 'MEMBER_REVOKED';
    await act(async () => { await refreshOrgList(); });
    const retry = () => page.getByRole('button', { name: '重新读取成员身份' });
    state.failure = 'SERVICE_UNAVAILABLE';
    await act(async () => { fireEvent.click(retry()); });
    expect(page.getByText(/未接受当前成员资格/)).toBeVisible();
    expect(page.queryByRole('button', { name: '编辑组织' })).toBeNull();
    state.failure = '';
    state.peer = 'carol';
    await act(async () => { fireEvent.click(retry()); });
    expect(page.getByText('carol')).toBeVisible();
    expect(page.queryByText('bob')).toBeNull();
    expect(page.getByRole('button', { name: '邀请成员' })).toBeEnabled();
  });

  it('coalesces visible reads and ignores a late success superseded by an explicit revocation', async () => {
    const { open, state, reads } = setup();
    const page = await open();
    await page.findByText('bob');
    const before = reads().length;
    let release!: () => void;
    state.delay = new Promise<void>(resolve => { release = resolve; });
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    await signal('visibilitychange');
    await signal('focus');
    expect(reads()).toHaveLength(before);
    visibility.mockReturnValue('visible');
    await signal('visibilitychange');
    await signal('focus');
    await signal('online');
    expect(reads()).toHaveLength(before + 1);
    expect(page.queryByRole('button', { name: '邀请成员' })).toBeNull();
    state.delay = undefined;
    state.failure = 'MEMBER_REVOKED';
    await act(async () => { await refreshOrgList(); });
    await act(async () => { release(); });
    expect(page.queryByText('bob')).toBeNull();
    expect(page.getByText(/未接受当前成员资格/)).toBeVisible();
  });

  it('waits for the roster tab refresh before generating a link after cancel and reopen', async () => {
    const { open, state, port, reads } = setup();
    const page = await open({ page: 'org-manage', orgId: primary, tab: 'basics' });
    const before = reads().length;
    let release!: () => void;
    state.delay = new Promise<void>(resolve => { release = resolve; });
    await act(async () => { fireEvent.click(page.getByRole('tab', { name: '成员名册' })); });
    expect(reads()).toHaveLength(before + 1);
    const invite = page.getByRole('button', { name: '邀请成员' });
    fireEvent.click(invite);
    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    fireEvent.click(invite);
    const issue = () => screen.getByRole('button', { name: '生成邀请链接' });
    expect(issue()).toBeDisabled();
    fireEvent.click(issue());
    state.delay = undefined;
    await act(async () => { release(); });
    expect(reads()).toHaveLength(before + 1);
    expect(port.calls.some(call => call.method === 'org.invite')).toBe(false);
    expect(issue()).toBeEnabled();
    await act(async () => { fireEvent.click(issue()); });
    expect(reads()).toHaveLength(before + 2);
    expect(screen.getByRole('dialog', { name: '邀请链接已生成' })).toBeVisible();
    expect(port.calls.filter(call => call.method === 'org.invite')).toHaveLength(1);
  });

  it('preserves the existing invitation across a successful check without reissuing it', async () => {
    const { open, state, port } = setup();
    const page = await open({ page: 'org', orgId: primary, tab: 'invites' });
    fireEvent.click(await page.findByRole('button', { name: '生成邀请链接' }));
    expect(await page.findByRole('button', { name: '复制链接' })).toBeVisible();
    let release!: () => void;
    state.delay = new Promise<void>(resolve => { release = resolve; });
    await signal('focus');
    expect(page.queryByRole('button', { name: '复制链接' })).toBeNull();
    await act(async () => { release(); });
    expect(page.getByRole('button', { name: '复制链接' })).toBeVisible();
    expect(port.calls.filter(call => call.method === 'org.invite')).toHaveLength(1);
  });

  it.each(['confirmed', 'revoked', 'changed seat'])('guards a generated management invitation through a delayed roster check: %s', async result => {
    const { open, state, port, reads } = setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    const page = await open({ page: 'org-manage', orgId: primary, tab: 'roster' });
    fireEvent.click(await page.findByRole('button', { name: '邀请成员' }));
    const issue = await screen.findByRole('button', { name: '生成邀请链接' });
    await act(async () => { fireEvent.click(issue); });
    const original = await screen.findByRole('dialog', { name: '邀请链接已生成' });
    const copy = within(original).getByRole('button', { name: '复制链接' });
    const link = within(original).getByText(/^mobe:\/\/join/).textContent;
    await act(async () => { window.dispatchEvent(new Event('blur')); });
    const before = reads().length;
    let release!: () => void;
    state.delay = new Promise<void>(resolve => { release = resolve; });
    if (result === 'revoked') state.failure = 'MEMBER_REVOKED';
    if (result === 'changed seat') state.selfUid = 'u.ou_cccccccccccccccc';
    await signal('focus');
    expect(reads()).toHaveLength(before + 1);
    expect(screen.queryByRole('button', { name: /复制链接|生成邀请链接/ })).toBeNull();
    expect(screen.queryByText(/^mobe:\/\/join/)).toBeNull();
    await act(async () => { copy.click(); });
    expect(writeText).not.toHaveBeenCalled();
    await act(async () => { release(); });
    if (result === 'confirmed') {
      const restored = screen.getByRole('dialog', { name: '邀请链接已生成' });
      await act(async () => { fireEvent.click(within(restored).getByRole('button', { name: '复制链接' })); });
      expect(writeText).toHaveBeenCalledExactlyOnceWith(link);
    } else {
      if (result === 'revoked') expect(page.getByText(/未接受当前成员资格/)).toBeVisible();
      expect(screen.queryByRole('dialog')).toBeNull();
      state.failure = '';
      state.selfUid = 'u.ou_aaaaaaaaaaaaaaaa';
      await act(async () => { await refreshOrgList(); });
      expect(page.getByRole('button', { name: '邀请成员' })).toBeEnabled();
      expect(screen.queryByRole('dialog')).toBeNull();
      expect(screen.queryByText(/^mobe:\/\/join/)).toBeNull();
      expect(writeText).not.toHaveBeenCalled();
    }
    expect(port.calls.filter(call => call.method === 'org.invite')).toHaveLength(1);
  });

  it('rereads only the pinned space after reconnect and never polls the entire directory', async () => {
    const { open, port, state } = setup();
    const page = await open({ page: 'org', orgId: secondary, tab: 'members' });
    await page.findByText('bob');
    const before = port.calls.length;
    state.failure = 'SERVICE_UNAVAILABLE';
    await signal('focus');
    expect(page.getByText(/旧名单/)).toBeVisible();
    expect(page.queryByRole('button', { name: '邀请成员' })).toBeNull();
    state.failure = '';
    state.peer = 'carol';
    await signal('online');
    expect(page.getByText('carol')).toBeVisible();
    vi.useFakeTimers();
    await act(async () => { await vi.advanceTimersByTimeAsync(120_000); });
    expect(port.calls.slice(before)).toEqual(Array(2).fill({ method: 'orgfs.members', params: { spaceId: 'space-group-design' } }));
  });
});
