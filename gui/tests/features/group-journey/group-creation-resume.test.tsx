import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { TransportError } from '../../../src/client';
import { createWebGuiCapabilities } from '../../../src/app/capabilities';
import type { GroupAdminApi, GroupDetail, GroupMember } from '../../../src/features/chat-channels';
import { OrgDomainProvider, UNWIRED_SNAPSHOT, createUnwiredGateway, type OrgDomainSource } from '../../../src/features/org';
import { newOrgDetail } from '../../support/org-fixture-data';
import { renderWithNotifications } from '../../support/notify-harness';
import { GROUP_ID, GroupNewHarness } from './group-harness';

const actor = 'user:alice';
const title = '春季评审';
const agentId = 'a.researchaaaaaaaaaaaaaaaaaa';
const agentUri = 'agent:alice:device:research';
const person = (account: string, displayName: string, letter: string) => ({
  id: 'user:' + account, account, displayName, isMe: account === 'alice',
  role: account === 'alice' ? 'owner' as const : 'member' as const,
  chatTargetId: 'user:u.ou_' + letter.repeat(16), machineIds: [], agentIds: [], source: 'orgfs', sync: 'synced' as const,
});
const seat = (memberId: string): GroupMember => ({
  memberId, displayName: memberId.slice(5), kind: 'user', manager: memberId === actor, addedBy: actor, joinedAtMs: 100,
});
const root: GroupDetail = {
  conversationId: GROUP_ID, title, createdBy: actor, createdAtMs: 100, self: actor, canManageMembers: true,
  members: [seat(actor)],
};

function workspace(zhouVerified = true, withSession = true) {
  const people = [person('alice', 'Alice', 'a'), person('zhou', '小周', zhouVerified ? 'b' : 'a'), person('lin', '小林', 'c')];
  const source: OrgDomainSource = {
    initial: {
      ...UNWIRED_SNAPSHOT, status: 'ready', currentOrgId: 'first',
      orgs: ['first', 'other'].map(id => ({
        id, name: id, kind: 'work', role: 'owner', lifecycle: 'active', ownerLabel: 'Alice', authorityDevice: true,
        deviceCount: 1, parentId: null, tailnetId: null,
      })),
    },
    createGateway: store => ({
      ...createUnwiredGateway(),
      async refresh(id) {
        store.update(state => ({ ...state, orgs: state.orgs?.map(row => ({ ...row })) ?? [] }));
        return id ? this.loadOrgDetail(id) : { kind: 'ok', value: undefined };
      },
      async loadOrgDetail(id) {
        store.update(state => ({ ...state, details: { ...state.details, [id]: { ...newOrgDetail(), people } } }));
        return { kind: 'ok', value: undefined };
      },
    }),
  };
  const navigate = vi.fn();
  const createGroup = vi.fn<GroupAdminApi['createGroup']>(async () => root);
  let answer!: () => void;
  const addMember = vi.fn<GroupAdminApi['addMember']>(() => new Promise(resolve => {
    answer = () => resolve({ conversationId: GROUP_ID, members: [...root.members, seat('user:zhou')], entryId: 'added' });
  }));
  const groupAdmin: GroupAdminApi = { createGroup, addMember, getGroup: async () => root, removeMember: vi.fn() };
  const onCreateOrg = vi.fn();
  let switchOrg!: (id: string) => void;
  let finishLoading!: () => void;
  const open = (currentOrgId: string | null = 'first', account = actor, generation = 'one', loading = false) => {
    const capabilities = {
      ...createWebGuiCapabilities(), groupAdmin, ...(withSession ? { chatSession: { actor: account, generation } } : {}),
      chatTargets: async () => [{
        targetKind: 'agent', targetUri: agentUri, actor: agentUri, deliverable: true, agentId, displayName: 'Research',
      }],
    };
    const orgs: OrgDomainSource = currentOrgId ? source : {
      initial: { ...source.initial, currentOrgId: null, status: loading ? 'loading' : 'ready', orgs: [] },
      createGateway(store) {
        finishLoading = () => store.update(() => source.initial);
        return source.createGateway(store);
      },
    };
    function Form() {
      const [org, select] = useState(currentOrgId);
      switchOrg = select;
      return <GroupNewHarness capabilities={capabilities} currentOrgId={org ?? undefined}
        navigate={navigate} onCreateOrg={onCreateOrg} />;
    }
    return renderWithNotifications(<OrgDomainProvider source={orgs}><Form /></OrgDomainProvider>);
  };
  async function submit(withAgent = false) {
    const page = open();
    const choices = [/小周/, /小林/];
    if (withAgent) choices.push(/Research/);
    for (const name of choices) {
      await waitFor(() => expect(screen.getByRole('switch', { name })).toBeEnabled());
      fireEvent.click(screen.getByRole('switch', { name }));
    }
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: title } });
    fireEvent(window, new Event('beforeunload'));
    expect(window.history.state.mobeGroupNewDrafts).toBeDefined();
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
    await waitFor(() => expect(createGroup).toHaveBeenCalledOnce());
    return page;
  }
  return { createGroup, addMember, submit, open, navigate, answer: () => answer(), onCreateOrg,
    openLoading: () => open(null, actor, 'one', true), finishLoading: () => act(() => finishLoading()),
    switchOrg: (id: string) => act(() => switchOrg(id)) };
}

afterEach(() => window.history.replaceState(null, ''));

it('clears the confirmed draft immediately and preserves only the original root while the first addition is pending', async () => {
  const work = workspace();
  const first = await work.submit();
  await waitFor(() => expect(work.addMember).toHaveBeenCalledOnce());
  expect(window.history.state?.mobeGroupNewDrafts).toBeUndefined();
  first.unmount();
  const resumed = work.open();
  expect(await screen.findByRole('alert')).toHaveTextContent(/已创建.*小周.*小林/);
  expect(screen.getByLabelText('群聊名称')).toHaveValue('');
  const create = screen.getByRole('button', { name: '创建群聊' });
  expect(create).toBeDisabled();
  fireEvent.click(create);
  await act(async () => work.answer());
  expect(work.navigate).not.toHaveBeenCalled();
  expect(work.createGroup).toHaveBeenCalledOnce();
  expect(work.addMember).toHaveBeenCalledOnce();
  expect(screen.getByRole('button', { name: '创建群聊' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '打开原群' }));
  expect(work.navigate).toHaveBeenCalledExactlyOnceWith({ page: 'chat', conversationId: GROUP_ID, orgId: 'first' });
  resumed.unmount();
  work.open();
  expect(await screen.findByLabelText('群聊名称')).toHaveValue('');
  expect(screen.queryByRole('button', { name: '打开原群' })).toBeNull();
});

it('keeps the original group separate from a new session, actor and organization sharing the same API', async () => {
  const work = workspace();
  const first = await work.submit();
  await waitFor(() => expect(work.addMember).toHaveBeenCalledOnce());
  first.unmount();
  for (const page of [() => work.open('other'), () => work.open('first', 'user:other'), () => work.open('first', actor, 'two')]) {
    const form = page();
    expect(await screen.findByLabelText('群聊名称')).toHaveValue('');
    expect(screen.queryByRole('button', { name: '打开原群' })).toBeNull();
    expect(screen.queryByText(/春季评审/)).toBeNull();
    form.unmount();
  }
  const other = work.open('other');
  fireEvent.change(await screen.findByLabelText('群聊名称'), { target: { value: '另一组织的草稿' } });
  fireEvent(window, new Event('beforeunload'));
  other.unmount();
  await act(async () => work.answer());
  const original = work.open();
  const open = await screen.findByRole('button', { name: '打开原群' });
  expect(screen.getByLabelText('群聊名称')).toHaveValue('');
  expect(work.navigate).not.toHaveBeenCalled();
  fireEvent.click(open);
  expect(work.navigate).toHaveBeenCalledExactlyOnceWith({ page: 'chat', conversationId: GROUP_ID, orgId: 'first' });
  original.unmount();
  work.open('other');
  expect(await screen.findByLabelText('群聊名称')).toHaveValue('另一组织的草稿');
  expect(work.createGroup).toHaveBeenCalledOnce();
  expect(work.addMember).toHaveBeenCalledOnce();
});

it.each(['first', 'other'])('keeps pending creation and its receipt scoped on reopening %s', async org => {
  const work = workspace();
  let created!: () => void;
  work.createGroup.mockImplementationOnce(() => new Promise(resolve => {
    created = () => resolve({ ...root, members: [...root.members, { ...seat(agentId), kind: 'agent' }] });
  }));
  const first = await work.submit(true);
  expect(work.createGroup).toHaveBeenCalledWith(expect.objectContaining({ members: [agentId], title }));
  first.unmount();
  const form = work.open(org);
  const agent = await screen.findByRole('switch', { name: /Research/ });
  if (org === 'other') {
    expect.soft(screen.getByLabelText('群聊名称')).toHaveValue('');
    expect.soft(agent).not.toBeChecked();
  }
  await act(async () => created());
  expect(screen.getByLabelText('群聊名称')).toHaveValue('');
  expect(screen.getByRole('switch', { name: /Research/ })).not.toBeChecked();
  if (org === 'other') {
    expect(screen.queryByRole('button', { name: '打开原群' })).toBeNull();
    fireEvent(window, new Event('beforeunload'));
    form.unmount();
    const other = work.open('other');
    expect(await screen.findByLabelText('群聊名称')).toHaveValue('');
    expect(await screen.findByRole('switch', { name: /Research/ })).not.toBeChecked();
    other.unmount();
    work.open();
  }
  expect(await screen.findByRole('button', { name: '打开原群' })).toBeEnabled();
  expect(screen.getByRole('button', { name: '创建群聊' })).toBeDisabled();
  expect(window.history.state?.mobeGroupNewDrafts).toBeUndefined();
  expect(work.createGroup).toHaveBeenCalledOnce();
  expect(work.addMember).not.toHaveBeenCalled();
  expect(work.navigate).not.toHaveBeenCalled();
});

async function chooseAgent(name: string) {
  const agent = await screen.findByRole('switch', { name: /Research/ });
  fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: name } });
  if (agent.getAttribute('aria-checked') !== 'true') fireEvent.click(agent);
}

async function expectDraft(name: string, selected: boolean) {
  const agent = await screen.findByRole('switch', { name: /Research/ });
  expect.soft(screen.getByLabelText('群聊名称')).toHaveValue(name);
  expect.soft(agent).toHaveAttribute('aria-checked', String(selected));
}

it.each(['in place', 'on remount'])('keeps the other draft when dismissing an unknown creation %s', async mode => {
  const work = workspace();
  const page = work.open('other');
  await chooseAgent('乙组草稿');
  const person = () => screen.getByRole('switch', { name: /小周/ });
  await waitFor(() => expect(person()).toBeEnabled());
  fireEvent.click(person());
  fireEvent(window, new Event('beforeunload'));
  work.switchOrg('first');
  await chooseAgent('甲组未决');
  work.createGroup.mockRejectedValueOnce(new TransportError('network', 'DAEMON_UNAVAILABLE', 'lost', {
    method: 'conversations.create', requestId: 'req-lost', status: 400, dispatch: 'unknown',
    catalogDigest: 'd1', attempts: 1, startedAt: 1, durationMs: 4,
  }));
  fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
  expect(await screen.findByText(/建群结果未知/)).toBeVisible();
  if (mode === 'on remount') page.unmount();
  else work.switchOrg('other');
  const other = mode === 'on remount' ? work.open('other') : page;
  const discard = await screen.findByRole('button', { name: '放弃' });
  expect(screen.getByLabelText('群聊名称')).toBeDisabled();
  expect(screen.queryByRole('button', { name: '重试建群' })).toBeNull();
  fireEvent.click(discard);
  async function verify() {
    await expectDraft('乙组草稿', true);
    await waitFor(() => expect(person()).toBeEnabled());
    expect.soft(person()).toBeChecked();
  }
  await verify();
  other.unmount();
  const again = work.open('other');
  await verify();
  again.unmount();
  workspace().open('other');
  await verify();
  expect(work.createGroup).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ title: '甲组未决' }));
  expect(work.addMember).not.toHaveBeenCalled();
});

it.each(['pending', 'unknown'])('saves a memory-only draft on refresh during another organization’s %s creation', async status => {
  const work = workspace();
  const page = work.open('other');
  const person = () => screen.getByRole('switch', { name: /小周/ });
  await waitFor(() => expect(person()).toBeEnabled());
  fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '乙组新草稿' } });
  fireEvent.click(person());
  expect(window.history.state?.mobeGroupNewDrafts).toBeUndefined();
  work.switchOrg('first');
  await chooseAgent('甲组未决');
  let loseReceipt!: () => void;
  work.createGroup.mockImplementationOnce(() => new Promise((_, reject) => {
    loseReceipt = () => reject(new TransportError('network', 'DAEMON_UNAVAILABLE', 'lost', {
      method: 'conversations.create', requestId: 'req-refresh', status: 400, dispatch: 'unknown',
      catalogDigest: 'd1', attempts: 1, startedAt: 1, durationMs: 4,
    }));
  }));
  fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
  await waitFor(() => expect(work.createGroup).toHaveBeenCalledOnce());
  if (status === 'unknown') await act(async () => loseReceipt());
  fireEvent(window, new Event('beforeunload'));
  expect(window.history.state?.mobeGroupNewDrafts).toBeUndefined();
  work.switchOrg('other');
  await expectDraft('乙组新草稿', false);
  expect(screen.getByLabelText('群聊名称')).toBeDisabled();
  fireEvent(window, new Event('beforeunload'));
  page.unmount();
  if (status === 'pending') await act(async () => loseReceipt());
  for (const open of [() => workspace().open('other', actor, 'two'), () => workspace().open('other', 'user:bob')]) {
    const fresh = open();
    await expectDraft('', false);
    fresh.unmount();
  }
  workspace().open('other');
  await expectDraft('乙组新草稿', false);
  await waitFor(() => expect(person()).toBeEnabled());
  expect(person()).toBeChecked();
  expect(work.createGroup).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ title: '甲组未决', members: [agentId] }));
  expect(work.addMember).not.toHaveBeenCalled();
});

it.each(['pending', 'unknown'])('keeps a connection-only draft opened during another organization’s %s creation', async status => {
  const work = workspace(true, false);
  const page = work.open('other');
  await chooseAgent('本机乙组');
  fireEvent(window, new Event('beforeunload'));
  expect(window.history.state?.mobeGroupNewDrafts).toBeUndefined();
  work.switchOrg('first');
  await chooseAgent('本机甲组');
  let loseReceipt!: () => void;
  work.createGroup.mockImplementationOnce(() => new Promise((_, reject) => {
    loseReceipt = () => reject(new TransportError('network', 'DAEMON_UNAVAILABLE', 'lost', {
      method: 'conversations.create', requestId: 'req-local', status: 400, dispatch: 'unknown',
      catalogDigest: 'd1', attempts: 1, startedAt: 1, durationMs: 4,
    }));
  }));
  fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
  await waitFor(() => expect(work.createGroup).toHaveBeenCalledOnce());
  if (status === 'pending') work.switchOrg('other');
  await act(async () => loseReceipt());
  if (status === 'unknown') work.switchOrg('other');
  fireEvent(window, new Event('beforeunload'));
  expect(window.history.state?.mobeGroupNewDrafts).toBeUndefined();
  const discard = await screen.findByRole('button', { name: '放弃' });
  expect(screen.getByLabelText('群聊名称')).toBeDisabled();
  expect(screen.queryByRole('button', { name: '重试建群' })).toBeNull();
  fireEvent.click(discard);
  await expectDraft('本机乙组', true);
  page.unmount();
  const again = work.open('other');
  await expectDraft('本机乙组', true);
  again.unmount();
  workspace(true, false).open('other');
  await expectDraft('', false);
  expect(work.createGroup).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ title: '本机甲组' }));
});

it('keeps the first organization draft and never restores it into the second before or after successful creation', async () => {
  const work = workspace();
  const first = work.open();
  await chooseAgent('甲组草稿');
  fireEvent.click(screen.getByRole('button', { name: '前往组织设置' }));
  first.unmount();
  const second = work.open('other');
  await expectDraft('', false);
  await chooseAgent(title);
  fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
  await waitFor(() => expect(work.navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: GROUP_ID, orgId: 'other' }));
  expect(work.createGroup).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ title, members: [agentId] }));
  second.unmount();
  const reopened = work.open('other');
  await expectDraft('', false);
  reopened.unmount();
  const reconnected = workspace().open('other');
  await expectDraft('', false);
  reconnected.unmount();
  workspace().open();
  await expectDraft('甲组草稿', true);
});

it('restores each draft on in-place organization changes, including after editing or cancelling another', async () => {
  const work = workspace();
  const page = work.open();
  await chooseAgent('甲组草稿');
  await waitFor(() => expect(screen.getByRole('switch', { name: /小周/ })).toBeEnabled());
  fireEvent.click(screen.getByRole('switch', { name: /小周/ }));
  work.switchOrg('other');
  await expectDraft('', false);
  await waitFor(() => expect(screen.getByRole('switch', { name: /小周/ })).toBeEnabled());
  expect(screen.getByRole('switch', { name: /小周/ })).not.toBeChecked();
  fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '乙组草稿' } });
  fireEvent(window, new Event('beforeunload'));
  work.switchOrg('first');
  await expectDraft('甲组草稿', true);
  await waitFor(() => expect(screen.getByRole('switch', { name: /小周/ })).toBeEnabled());
  expect.soft(screen.getByRole('switch', { name: /小周/ })).toBeChecked();
  fireEvent(window, new Event('beforeunload'));
  work.switchOrg('other');
  await expectDraft('乙组草稿', false);
  fireEvent.click(screen.getByRole('button', { name: '取消' }));
  page.unmount();
  const reconnected = workspace().open('other');
  await expectDraft('', false);
  reconnected.unmount();
  workspace().open();
  await expectDraft('甲组草稿', true);
  await waitFor(() => expect(screen.getByRole('switch', { name: /小周/ })).toBeEnabled());
  expect(screen.getByRole('switch', { name: /小周/ })).toBeChecked();
});

it.each(['in place', 'after remount'])('moves the first-organization wizard draft once %s and clears it on success', async mode => {
  const work = workspace();
  const wizard = work.open(null);
  await chooseAgent('向导草稿');
  fireEvent.click(screen.getByRole('button', { name: '先创建组织' }));
  expect(work.onCreateOrg).toHaveBeenCalledOnce();
  if (mode === 'in place') work.switchOrg('first');
  else wizard.unmount();
  const first = mode === 'in place' ? wizard : work.open();
  await expectDraft('向导草稿', true);
  fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: title } });
  first.unmount();
  const reconnected = workspace().open();
  await expectDraft(title, true);
  reconnected.unmount();
  const returned = work.open();
  fireEvent.click(await screen.findByRole('button', { name: '创建群聊' }));
  await waitFor(() => expect(work.navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: GROUP_ID, orgId: 'first' }));
  returned.unmount();
  expect(window.history.state?.mobeGroupNewDrafts).toBeUndefined();
  const another = workspace().open('other');
  await expectDraft('', false);
  another.unmount();
  work.open(null);
  await expectDraft('', false);
});

it('does not move an unsubmitted draft with no organization unless the wizard was invoked', async () => {
  const work = workspace();
  const page = work.open(null);
  await chooseAgent('个人草稿');
  fireEvent(window, new Event('beforeunload'));
  page.unmount();
  const scoped = work.open();
  await expectDraft('', false);
  scoped.unmount();
  work.open(null);
  await expectDraft('个人草稿', true);
});

it('retains the first-organization wizard on remount while loading organizations without changing other drafts', async () => {
  const work = workspace();
  const other = work.open('other');
  await chooseAgent('乙组草稿');
  fireEvent(window, new Event('beforeunload'));
  other.unmount();
  const wizard = work.open(null);
  await chooseAgent('向导草稿');
  fireEvent.click(screen.getByRole('button', { name: '先创建组织' }));
  wizard.unmount();
  const fresh = workspace();
  const loading = fresh.openLoading();
  await expectDraft('向导草稿', true);
  fresh.finishLoading();
  await expectDraft('向导草稿', true);
  loading.unmount();
  const first = workspace().open();
  await expectDraft('向导草稿', true);
  first.unmount();
  const untouched = workspace().open('other');
  await expectDraft('乙组草稿', true);
  untouched.unmount();
  fresh.open(null);
  await expectDraft('', false);
});

it('restores a legacy history draft only for its recorded organization and clears it on cancel', async () => {
  const old = { version: 1, actor, generation: 'one', orgId: 'first', title, memberIds: [agentId] };
  window.history.replaceState({ other: 1, mobeGroupNewDrafts: { [actor + '\0one']: old } }, '');
  const other = workspace().open('other');
  await expectDraft('', false);
  other.unmount();
  workspace().open();
  await expectDraft(title, true);
  fireEvent.click(screen.getByRole('button', { name: '取消' }));
  expect(window.history.state).toEqual({ other: 1 });
});

it('consumes only the created organization draft when both have the same title and agent in memory and history', async () => {
  const work = workspace();
  for (const org of ['first', 'other']) {
    const page = work.open(org);
    await chooseAgent(title);
    fireEvent(window, new Event('beforeunload'));
    page.unmount();
  }
  expect(Object.values(window.history.state.mobeGroupNewDrafts)).toEqual(expect.arrayContaining([
    expect.objectContaining({ orgId: 'first', title, memberIds: [agentId] }),
    expect.objectContaining({ orgId: 'other', title, memberIds: [agentId] }),
  ]));
  const second = work.open('other');
  await expectDraft(title, true);
  fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
  await waitFor(() => expect(work.navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: GROUP_ID, orgId: 'other' }));
  expect(work.createGroup).toHaveBeenCalledOnce();
  second.unmount();
  expect(Object.values(window.history.state.mobeGroupNewDrafts)).toEqual([
    expect.objectContaining({ orgId: 'first', title, memberIds: [agentId] }),
  ]);
  for (const connection of [work, workspace()]) {
    const other = connection.open('other');
    await expectDraft('', false);
    other.unmount();
    const first = connection.open();
    await expectDraft(title, true);
    first.unmount();
  }
});

it('removes a person whose identity no longer verifies on restore, keeping the local selection', async () => {
  const first = workspace().open();
  await chooseAgent(title);
  await waitFor(() => expect(screen.getByRole('switch', { name: /小周/ })).toBeEnabled());
  fireEvent.click(screen.getByRole('switch', { name: /小周/ }));
  fireEvent(window, new Event('beforeunload'));
  first.unmount();
  const changed = workspace(false);
  changed.open();
  await expectDraft(title, true);
  await waitFor(() => expect(Object.values(window.history.state.mobeGroupNewDrafts)).toEqual([
    expect.objectContaining({ orgId: 'first', title, memberIds: [agentId] }),
  ]));
  expect(screen.getByRole('switch', { name: /小周/ })).not.toBeChecked();
  expect(changed.createGroup).not.toHaveBeenCalled();
  expect(changed.addMember).not.toHaveBeenCalled();
});
