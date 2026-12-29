import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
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

function workspace() {
  const people = [person('alice', 'Alice', 'a'), person('zhou', '小周', 'b'), person('lin', '小林', 'c')];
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
  const open = (currentOrgId = 'first', account = actor, generation = 'one') => {
    const capabilities = {
      ...createWebGuiCapabilities(), groupAdmin, chatSession: { actor: account, generation },
      chatTargets: async () => [{
        targetKind: 'agent', targetUri: agentUri, actor: agentUri, deliverable: true, agentId, displayName: 'Research',
      }],
    };
    return renderWithNotifications(<OrgDomainProvider source={source}>
      <GroupNewHarness capabilities={capabilities} currentOrgId={currentOrgId} navigate={navigate} />
    </OrgDomainProvider>);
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
  return { createGroup, addMember, submit, open, navigate, answer: () => answer() };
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
  expect(work.navigate).toHaveBeenCalledExactlyOnceWith({ page: 'chat', conversationId: GROUP_ID });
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
  expect(work.navigate).toHaveBeenCalledExactlyOnceWith({ page: 'chat', conversationId: GROUP_ID });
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
