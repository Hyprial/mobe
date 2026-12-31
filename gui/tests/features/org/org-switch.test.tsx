import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { TabDrafts } from '../../../src/features/chat-channels';
import { deviceModule } from '../../../src/app/routes/device';
import { createOrgLiveSource, type OrgStore } from '../../../src/features/org';
import { orgBackendFor } from '../../support/org-backend';
import { appReducer, createEmptyState } from '../../../src/state/appReducer';
import { authenticatedTestActions } from '../../support/demo-baseline';
import {
  domainError, harnessRoute, harnessShell, harnessViewedOrg, notServed, orgList, orgPortDouble, refreshOrgList, renderOrgShell, sidebar,
} from '../../support/org/shell-harness';

const source = { org: 'group-acme', spaceId: 'space-acme', current: true, role: 'owner' } as const;
const target = { org: 'group-beta', spaceId: 'space-beta', role: 'owner' } as const;
const workspaces = [source, target];
const time = '2026-12-09T09:30:00Z';
const self = { owner: 'me', deviceId: 'device-a' };
const pill = () => within(sidebar()).findByRole('button', { name: '当前组织，点击切换' });

const failures = [
  'org.network', 'orgfs.members', 'revoked', 'space', 'owner', 'device', 'seat',
  'missing uid', 'invalid uid', 'conflicting uid', 'duplicate seat',
] as const;

async function setup(failed?: typeof failures[number], waitAt: 'list' | 'network' | 'members' = 'network') {
  let release!: () => void;
  let started = false;
  let exited = false;
  let deny = false;
  let denyTarget = false;
  const seatRead = vi.fn();
  const pending = new Promise<void>(resolve => { release = resolve; });
  const port = orgPortDouble(async (method, params) => {
    if (method === 'org.list') {
      if (started && waitAt === 'list') await pending;
      return { ...orgList(workspaces), leftOrgs: exited ? [target.org] : [] };
    }
    if (method === 'targets') return { targets: [] };
    if (method === 'hosts') return { hosts: [] };
    if (method === 'orgfs.spaces') return { spaces: workspaces.map(row => ({
      space_id: row.spaceId, name: row.org, owner: 'user:me', created_at: time,
    })) };
    if (method === 'orgfs.ls') return { nodes: [] };
    if (method === 'orgfs.status') return { space_id: params.spaceId, synced: true };
    if ((method === 'org.network' && params.org === target.org)
      || (method === 'orgfs.members' && params.spaceId === target.spaceId)) {
      if (method === 'org.network' && waitAt === 'network' || method === 'orgfs.members' && waitAt === 'members') await pending;
      if (method === failed) throw domainError('IPC_TIMEOUT', failed);
    }
    if (method === 'org.network') {
      const org = String(params.org);
      const checked = org === target.org;
      return {
        orgs: [org], unavailableOrgs: [], dataProblems: [],
        self: checked && failed === 'owner' ? { ...self, owner: 'other' } : self,
        directory: { [org]: checked && failed === 'device' ? [] : [{ ...self, presence: 'online', updatedAt: time }] },
      };
    }
    if (method === 'orgfs.members') {
      const checked = params.spaceId === target.spaceId;
      const seat = {
        space_id: checked && failed === 'space' ? source.spaceId : params.spaceId,
        user: 'user:me', mode: 'rw', added_by: 'user:me', added_at: time,
        ...(checked && failed === 'missing uid' ? {} : {
          uidRef: checked && failed === 'invalid uid' ? 'u.me' : 'u.ou_aaaaaaaaaaaaaaaa',
        }),
      };
      if (checked && waitAt === 'members') {
        Object.defineProperty(seat, 'uidRef', { get: () => { seatRead(); return 'u.ou_aaaaaaaaaaaaaaaa'; } });
      }
      const members = checked && failed === 'seat' ? [] : [seat];
      if (checked && failed === 'conflicting uid') members.push({ ...seat, user: 'user:other' });
      if (checked && failed === 'duplicate seat') members.push({ ...seat, uidRef: 'u.ou_bbbbbbbbbbbbbbbb' });
      return {
        identityError: checked && failed === 'revoked' ? 'MEMBER_REVOKED' : undefined,
        members,
      };
    }
    return notServed(method);
  });
  const drafts = new TabDrafts({ getItem: () => null, setItem: () => {}, removeItem: () => {} }, 'session-a', false);
  const retire = vi.spyOn(drafts, 'retire');
  const address = ['group', 'original'] as const;
  drafts.allow([], [{ conversationId: address[1] }]);
  drafts.save(address, '未发原稿');
  let store!: OrgStore;
  const live = createOrgLiveSource(orgBackendFor(port), (method, params) => ({
    available: method !== 'orgfs.members' || !deny && !(denyTarget && (params as { spaceId?: string } | undefined)?.spaceId === target.spaceId),
  }));
  await renderOrgShell(port, { capabilities: {
    orgSource: { ...live, createGateway(value) { store = value; return live.createGateway(value); } },
    account: { ...authenticatedTestActions(), getAccountState: async () => ({
      account: { status: 'authenticated', owner: self.owner }, device: { status: 'ready' },
    }) },
    chatDrafts: { owner: self.owner, store: drafts },
  } });
  await waitFor(async () => expect(await pill()).toHaveTextContent('acme'));
  const work = screen.getByRole('heading', { name: '探针页' });
  fireEvent.click(await pill());
  const menu = await screen.findByRole('group', { name: '切换组织' });
  const start = port.calls.length;
  const prior = harnessShell();
  started = true;
  await act(async () => { fireEvent.click(within(menu).getByRole('button', { name: 'beta' })); });
  const calls = () => port.calls.slice(start);
  return {
    prior,
    seatRead,
    deny: () => { deny = true; },
    denyTarget: () => { denyTarget = true; },
    markExited: () => { exited = true; },
    replaceList: () => act(() => store.update(state => ({ ...state, orgs: [...state.orgs!] }))),
    replaceExitList: () => act(() => store.update(state => ({ ...state, leftOrgs: [target.org] }))),
    replaceDetail: () => act(() => store.update(state => ({
      ...state, details: { ...state.details, [target.org]: { ...state.details[source.org], identityError: 'MEMBER_REVOKED' } },
    }))),
    release: () => act(async () => { release(); }),
    calls,
    originalDraft: () => drafts.read(address)?.text,
    assertNoWrites() {
      expect(calls().map(row => row.method)).not.toContain('org.use');
      const reads = new Set(['org.list', 'targets', 'hosts', 'orgfs.spaces', 'orgfs.ls', 'orgfs.status',
        'org.network', 'orgfs.members', 'onboarding.status']);
      expect(calls().filter(row => !reads.has(row.method))).toEqual([]);
      expect(retire).not.toHaveBeenCalled();
      expect(harnessRoute()).toEqual({ page: 'feed' });
      expect(screen.getByRole('heading', { name: '探针页' })).toBe(work);
    },
  };
}

it('verifies only the selected organization before committing the switch on the original work page', async () => {
  const switcher = await setup();
  const pendingSelection = harnessViewedOrg();
  await switcher.release();
  await waitFor(() => expect(harnessViewedOrg()).toBe(target.org));
  switcher.assertNoWrites();
  expect(switcher.calls().filter(row => row.method === 'org.network').map(row => row.params.org)).toEqual([target.org]);
  expect(switcher.calls().filter(row => row.method === 'orgfs.members').map(row => row.params.spaceId)).toEqual([target.spaceId]);
  expect(pendingSelection).toBeNull();
});

it.each(failures)('keeps the original selection and draft if %s fails', async method => {
  const switcher = await setup(method);
  await switcher.release();
  switcher.assertNoWrites();
  expect(harnessViewedOrg()).toBeNull();
  expect(await pill()).toHaveTextContent('acme');
  expect(switcher.originalDraft()).toBe('未发原稿');
  const read = ['owner', 'device', 'org.network'].includes(method) ? 'org.network' : 'orgfs.members';
  expect(switcher.calls().filter(row => row.method === read)).toHaveLength(1);
  if (read === 'org.network') expect(switcher.calls().some(row => row.method === 'orgfs.members')).toBe(false);
  expect(await screen.findByText(/切换组织失败|组织切换失败|无法切换组织|未能切换组织|无法切换到.*beta/)).toBeVisible();
});

it.each(['markExited', 'deny', 'denyTarget', 'replaceList', 'replaceExitList', 'replaceDetail', 'newerSelection'] as const)(
  'stops after the list and reads no target details on %s', async reason => {
    const switcher = await setup(undefined, 'list');
    if (reason === 'newerSelection') {
      act(() => harnessShell().setCurrentOrgId(target.org));
      act(() => harnessShell().setCurrentOrgId(null));
    } else switcher[reason]();
    await switcher.release();
    expect(switcher.calls().filter(call => call.method === 'org.list')).toHaveLength(1);
    expect(switcher.calls().filter(call => ['org.network', 'orgfs.members'].includes(call.method))).toEqual([]);
    expect(harnessViewedOrg()).toBeNull();
    expect(switcher.originalDraft()).toBe('未发原稿');
    switcher.assertNoWrites();
  },
);

it.each(['network', 'members'] as const)('rejects a revoked read while %s is pending', async stage => {
  const switcher = await setup(undefined, stage);
  switcher.deny();
  await switcher.release();
  expect(switcher.calls().filter(row => row.method === 'orgfs.members')).toHaveLength(stage === 'members' ? 1 : 0);
  expect(switcher.seatRead).not.toHaveBeenCalled();
  expect(harnessViewedOrg()).toBeNull();
  switcher.assertNoWrites();
});

it.each(['replaceDetail', 'replaceExitList'] as const)('rejects a late roster after %s', async action => {
  const switcher = await setup(undefined, 'members');
  switcher[action]();
  await switcher.release();
  expect(switcher.calls().filter(row => row.method === 'orgfs.members')).toHaveLength(1);
  expect(switcher.seatRead).not.toHaveBeenCalled();
  expect(harnessViewedOrg()).toBeNull();
  switcher.assertNoWrites();
});

it('rechecks on return, keeps the original draft and rejects actions captured before the two switches', async () => {
  const switcher = await setup();
  await switcher.release();
  await waitFor(() => expect(harnessViewedOrg()).toBe(target.org));
  fireEvent.click(await pill());
  const menu = await screen.findByRole('group', { name: '切换组织' });
  fireEvent.click(within(menu).getByRole('button', { name: 'acme' }));
  await waitFor(() => expect(harnessViewedOrg()).toBeNull());
  act(() => {
    switcher.prior.moveChat({ page: 'chat', conversationId: 'original' });
    switcher.prior.setCurrentOrgId(target.org);
  });
  expect(harnessViewedOrg()).toBeNull();
  expect(switcher.originalDraft()).toBe('未发原稿');
  switcher.assertNoWrites();
  expect(switcher.calls().filter(row => row.method === 'orgfs.members').map(row => row.params.spaceId))
    .toEqual([target.spaceId, source.spaceId]);
});

it('discards a late target check after a newer A to B to A selection', async () => {
  const switcher = await setup();
  act(() => harnessShell().setCurrentOrgId(target.org));
  expect(harnessViewedOrg()).toBe(target.org);
  act(() => harnessShell().setCurrentOrgId(null));
  expect(harnessViewedOrg()).toBeNull();
  await switcher.release();
  expect(switcher.calls().some(row => row.method === 'org.network' && row.params.org === target.org)).toBe(true);
  expect(harnessViewedOrg()).toBeNull();
  expect(await pill()).toHaveTextContent('acme');
  switcher.assertNoWrites();
});

it.each(['reordered', 'space-replaced', 'unchanged'])('scopes settings search to the resolved organisation when %s', async change => {
  const first = { ...source, current: false };
  let rows = orgList([first, target]);
  const port = orgPortDouble(method => method === 'org.list' ? rows : notServed(method));
  const history = async () => ({ entries: [], nextCursor: null });
  await renderOrgShell(port, { extraModules: [deviceModule], capabilities: {
    messageRead: {
      query: async () => [], lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
      conversations: history, history,
    },
    groupChatRead: { history },
  } });
  await waitFor(async () => expect(await pill()).toHaveTextContent('acme'));
  const shell = harnessShell();
  shell.lookupMemory!.settings = { query: '原关键词', filter: '私聊' };
  act(() => shell.navigate({ page: 'settings' }));
  const open = async () => fireEvent.click(await screen.findByRole('button', { name: '搜索消息' }));
  await open();
  const box = () => screen.getByRole('searchbox', { name: '消息正文' });
  expect(box()).toHaveValue('原关键词');
  fireEvent.change(box(), { target: { value: '正在编辑' } });
  fireEvent.click(screen.getByRole('button', { name: '群聊' }));
  if (change === 'reordered') rows = orgList([target, first]);
  if (change === 'space-replaced') rows = orgList([{ ...first, spaceId: 'replacement' }, target]);
  await act(async () => { await refreshOrgList(); });
  expect(harnessViewedOrg()).toBeNull();
  if (change === 'unchanged') {
    expect(box()).toHaveValue('正在编辑');
    expect(screen.getByRole('button', { name: '群聊' })).toHaveAttribute('aria-pressed', 'true');
  } else {
    expect(screen.queryByRole('dialog', { name: '搜索消息' })).toBeNull();
    await open();
    expect(box()).toHaveValue('');
    expect(screen.getByRole('button', { name: '全部' })).toHaveAttribute('aria-pressed', 'true');
  }
});

it.each(['removed', 'reordered', 'space-replaced', 'unchanged'])('uses the resolved default organisation when the list is %s', async change => {
  const first = { ...source, current: false };
  let rows = orgList([first, target]);
  const port = orgPortDouble(method => {
    if (method === 'org.list') return rows;
    if (method === 'targets') return { targets: [] };
    return notServed(method);
  });
  await renderOrgShell(port, { extraModules: [{
    id: 'conversations',
    pages: { chat: ({ shell }) => <output data-testid="chat-probe">{shell.lastChat?.conversationId ?? 'empty'}</output> },
  }] });
  await waitFor(async () => expect(await pill()).toHaveTextContent('acme'));
  const prior = harnessShell();
  act(() => prior.moveChat({ page: 'chat', conversationId: 'original' }));
  const original = await screen.findByTestId('chat-probe');
  expect(original).toHaveTextContent('original');
  if (change === 'removed') rows = orgList([target]);
  if (change === 'reordered') rows = orgList([target, first]);
  if (change === 'space-replaced') rows = orgList([{ ...first, spaceId: 'replacement' }, target]);
  await act(async () => { await refreshOrgList(); });
  expect(harnessViewedOrg()).toBeNull();
  expect(await pill()).toHaveTextContent(change === 'removed' || change === 'reordered' ? 'beta' : 'acme');
  if (change === 'unchanged') {
    expect(screen.getByTestId('chat-probe')).toBe(original);
    expect(harnessRoute()).toEqual({ page: 'chat', conversationId: 'original' });
    return;
  }
  expect(harnessRoute()).toEqual({ page: 'chat' });
  expect(screen.getByTestId('chat-probe')).not.toBe(original);
  expect(screen.getByTestId('chat-probe')).toHaveTextContent('empty');
  rows = orgList([first, target]);
  await act(async () => { await refreshOrgList(); });
  act(() => prior.moveChat({ page: 'chat', conversationId: 'late' }));
  expect(harnessRoute()).toEqual({ page: 'chat' });
});

it.each(['chat', 'feed'] as const)('retires the previous chat target and panel while keeping %s open', page => {
  const session = appReducer(createEmptyState(), { type: 'session-identity', identity: self.owner });
  const first = appReducer(session, { type: 'shell-current-org', orgId: source.org });
  const active = appReducer(first, { type: 'navigate', page: 'chat', orgId: source.org,
    conversationId: 'original', focusMessageId: 'original-message' });
  const work = page === 'chat' ? active : appReducer(active, { type: 'navigate', page: 'feed' });
  const panel = appReducer(work, { type: 'shell-panel', subject: { kind: 'group', conversationId: 'original' } });
  const next = appReducer(panel, { type: 'shell-current-org', orgId: target.org });
  expect(next.sessionIdentity).toBe(self.owner);
  expect(next.route).toEqual({ page });
  expect(next.shell).toMatchObject({ currentOrgId: target.org, lastChat: null, panel: null });
});

it('reads the target separately for selection, opening the roster and entering machines', async () => {
  const switcher = await setup();
  await switcher.release();
  await waitFor(() => expect(harnessViewedOrg()).toBe(target.org));
  switcher.assertNoWrites();
  let start = 0;
  function details() {
    const calls = switcher.calls();
    const phase = calls.slice(start);
    start = calls.length;
    expect(phase.filter(row => row.method === 'org.network').map(row => row.params.org)).toEqual([target.org]);
    expect(phase.filter(row => row.method === 'orgfs.members').map(row => row.params.spaceId)).toEqual([target.spaceId]);
    return phase.map(row => row.method).filter(method => ['org.list', 'org.network', 'orgfs.members'].includes(method));
  }
  expect(details()).toEqual(['org.list', 'org.network', 'orgfs.members']);
  fireEvent.click(await pill());
  const menu = await screen.findByRole('group', { name: '切换组织' });
  await act(async () => { fireEvent.click(within(menu).getByRole('button', { name: '组织名册 · beta' })); });
  expect(details().sort()).toEqual(['org.network', 'orgfs.members']);
  await act(async () => { fireEvent.click(screen.getByRole('tab', { name: '机器' })); });
  expect(details().sort()).toEqual(['org.list', 'org.network', 'orgfs.members']);
  expect(harnessViewedOrg()).toBe(target.org);
});
