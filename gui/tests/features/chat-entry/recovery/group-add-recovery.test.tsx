import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../../src/app/capabilities';
import { DomainError, MethodRefusedError } from '../../../../src/client';
import { GroupPanel, useGroupPanel } from '../../../../src/features/chat';
import { GroupAdminController, type GroupAdminApi, type GroupMember } from '../../../../src/features/chat-channels';
import { renderWithNotifications } from '../../../support/notify-harness';

const GROUP_A = 'g.aaaaaaaaaaaaaaaaaaaa';
const GROUP_B = 'g.bbbbbbbbbbbbbbbbbbbb';
const SELF = 'user:owner';
const ALICE = 'a.aliceaaaaaaaaaaaaaaaaaaaa';
const BOB = 'a.bobbbbbbbbbbbbbbbbbbbbbbb';

function member(memberId: string, displayName: string): GroupMember {
  return { memberId, displayName, kind: memberId === SELF ? 'user' : 'agent', manager: memberId === SELF, addedBy: SELF, joinedAtMs: 1 };
}

const owner = member(SELF, 'Owner');

function adminApi(addMember: GroupAdminApi['addMember'], groupMembers = () => [owner]): GroupAdminApi {
  return {
    getGroup: async conversationId => ({
      conversationId, title: '评审群', createdBy: SELF, createdAtMs: 1, self: SELF, canManageMembers: true, members: groupMembers(),
    }),
    addMember,
    createGroup: vi.fn(),
    removeMember: vi.fn(),
  };
}

type Targets = NonNullable<GuiCapabilities['chatTargets']>;
type AddResult = Awaited<ReturnType<GroupAdminApi['addMember']>>;

function target(agentId: string, name: string, displayName = name) {
  const uri = `agent:owner:node:${name.toLowerCase()}`;
  return { targetKind: 'agent', targetUri: uri, actor: uri, deliverable: true, agentId, displayName };
}

const alice = target(ALICE, 'Alice');
const bob = target(BOB, 'Bob');

function Panel({ caps, id }: { caps: GuiCapabilities; id: string }) {
  const view = useGroupPanel({
    conversationId: id, capabilities: caps, ports: undefined,
    canCall: () => true, canChangeAvatar: false, navigate: vi.fn(), openPanel: vi.fn(), notify: vi.fn(),
  });
  return <GroupPanel {...view} />;
}

function panelSession(api: GroupAdminApi, chatTargets: Targets) {
  const caps = { ...createWebGuiCapabilities(), groupAdmin: api, chatTargets };
  return async (id = GROUP_A) => {
    const harness = renderWithNotifications(<Panel id={id} caps={caps} />);
    await userEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    await userEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    return harness;
  };
}

async function submit(name: string) {
  const candidate = await screen.findByRole('checkbox', { name });
  expect(candidate).toBeEnabled();
  await userEvent.click(candidate);
  const add = screen.getByRole('button', { name: '下一步' });
  expect(add).toBeEnabled();
  await userEvent.click(add);
  await userEvent.click(screen.getByRole('button', { name: '确认添加' }));
}

function addReceipt(conversationId: string, added: GroupMember): AddResult {
  return { conversationId, members: [owner, added], entryId: null };
}

it.each([
  ['removed', 'Bob', 'Alice'],
  ['joined', '当前没有可选成员', 'Alice（群内名称） 已在群里。'],
  ['empty', '当前没有可选成员', ALICE],
  ['loading', '正在读取成员', 'Alice'],
  ['error', '成员读取失败', 'Alice'],
])('offers recovery after reopening with %s candidates', async (scenario, visibleState, recoveryLabel) => {
  let reopened = false;
  const groupMembers = () => reopened && scenario === 'joined' ? [owner, member(ALICE, 'Alice（群内名称）')] : [owner];
  const addMember = vi.fn<GroupAdminApi['addMember']>().mockRejectedValueOnce(new Error('receipt lost'));
  const targetLabel = scenario === 'empty' ? ALICE : 'Alice';
  const chatTargets: Targets = async () => {
    if (!reopened) return [scenario === 'empty' ? target(ALICE, 'Alice', ALICE) : alice];
    if (scenario === 'joined') return [alice];
    if (scenario === 'removed') return [bob];
    if (scenario === 'error') throw new Error('directory unavailable');
    if (scenario === 'loading') return new Promise(() => {});
    return [];
  };
  const api = adminApi(addMember, groupMembers);
  const getGroup = vi.spyOn(api, 'getGroup');
  const open = panelSession(api, chatTargets);
  const first = await open();
  await submit(targetLabel);
  const row = screen.getByRole('checkbox', { name: targetLabel }).closest('li')!;
  expect(await within(row).findByRole('button', { name: '核实结果' })).toBeEnabled();
  expect(screen.getAllByRole('button', { name: '放弃' })).toHaveLength(1);
  first.unmount();

  reopened = true;
  await open();
  const dismiss = await screen.findByRole('button', { name: '放弃' });
  if (scenario === 'removed') {
    expect(await screen.findByRole('checkbox', { name: visibleState })).toBeInTheDocument();
  } else {
    expect(await screen.findByText(visibleState)).toBeInTheDocument();
  }
  expect(screen.queryByRole('checkbox', { name: targetLabel })).toBeNull();
  const recovery = within(dismiss.closest('[role="status"]') as HTMLElement);
  expect(recovery.getByText(recoveryLabel, { exact: scenario === 'joined' })).toBeVisible();
  expect(addMember).toHaveBeenCalledTimes(1);
  const before = getGroup.mock.calls.length;
  await userEvent.click(recovery.getByRole('button', { name: '核实结果' }));
  await waitFor(() => expect(getGroup.mock.calls.length).toBeGreaterThan(before));
  expect(getGroup).toHaveBeenLastCalledWith(GROUP_A);
  expect(addMember).toHaveBeenCalledTimes(1);
  expect(api.removeMember).not.toHaveBeenCalled();
  expect(await screen.findByRole('button', { name: '放弃' })).toBeEnabled();
});

it('G10 checks the original add after its member appears and a different group succeeds', async () => {
  const addMember = vi.fn<GroupAdminApi['addMember']>()
    .mockRejectedValueOnce(new Error('receipt lost'))
    .mockResolvedValueOnce(addReceipt(GROUP_B, member(BOB, 'Bob')));
  const api = adminApi(addMember);
  const getGroup = vi.fn<GroupAdminApi['getGroup']>(async id => {
    const detail = await api.getGroup(id);
    return id === GROUP_A && addMember.mock.calls.length
      ? { ...detail, members: [owner, member(ALICE, 'Alice')] } : detail;
  });
  const open = panelSession({ ...api, getGroup }, async () => [alice, bob]);
  const first = await open();
  await submit('Alice');
  expect(await screen.findByText('Alice 已在群里。')).toBeVisible();
  expect(screen.getByRole('button', { name: '核实结果' })).toBeEnabled();
  expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled();
  expect(addMember).toHaveBeenCalledTimes(1);
  first.unmount();

  const second = await open(GROUP_B);
  expect(screen.queryByRole('button', { name: '放弃' })).toBeNull();
  expect(screen.queryByRole('button', { name: '核实结果' })).toBeNull();
  await submit('Bob');
  expect(await screen.findByRole('button', { name: '＋ 添加成员' })).toBeVisible();
  expect(addMember.mock.calls[1]?.[0]).toMatchObject({ conversationId: GROUP_B, member: BOB });
  second.unmount();

  await open();
  expect(addMember).toHaveBeenCalledTimes(2);
  const before = getGroup.mock.calls.length;
  await userEvent.click(await screen.findByRole('button', { name: '核实结果' }));
  await waitFor(() => expect(getGroup.mock.calls.length).toBeGreaterThan(before));
  expect(getGroup).toHaveBeenLastCalledWith(GROUP_A);
  expect(addMember).toHaveBeenCalledTimes(2);
  expect(api.removeMember).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled();
});

it.each(['joined', 'different owner', 'different group', 'different root', 'lost authority', 'read failed'])('G10 drops a stale add confirmation before submitting (%s)', async scenario => {
  const addMember = vi.fn<GroupAdminApi['addMember']>();
  const api = adminApi(addMember);
  let changed = false;
  const getGroup = vi.fn<GroupAdminApi['getGroup']>(async id => {
    const detail = await api.getGroup(id);
    if (!changed) return detail;
    if (scenario === 'joined') return { ...detail, members: [owner, member(ALICE, 'Alice')] };
    if (scenario === 'different owner') return { ...detail, self: 'user:other' };
    if (scenario === 'different root') return { ...detail, groupId: GROUP_B };
    if (scenario === 'lost authority') return { ...detail, canManageMembers: false };
    if (scenario === 'read failed') throw new Error('offline');
    return { ...detail, conversationId: GROUP_B };
  });
  const open = panelSession({ ...api, getGroup }, async () => [alice]);
  await open();
  await userEvent.click(await screen.findByRole('checkbox', { name: 'Alice' }));
  await userEvent.click(screen.getByRole('button', { name: '下一步' }));
  const confirm = await screen.findByRole('button', { name: '确认添加' });
  const before = getGroup.mock.calls.length;
  changed = true;
  await userEvent.click(confirm);
  await waitFor(() => expect(getGroup.mock.calls.length).toBeGreaterThan(before));
  expect(getGroup).toHaveBeenLastCalledWith(GROUP_A);
  expect(addMember).not.toHaveBeenCalled();
  expect(screen.queryByRole('dialog')).toBeNull();
});

it('blocks a new request while the same group has an unknown add', async () => {
  const addMember = vi.fn<GroupAdminApi['addMember']>()
    .mockRejectedValueOnce(new Error('receipt lost'))
    .mockResolvedValueOnce(addReceipt(GROUP_A, member(BOB, 'Bob')));
  const controller = new GroupAdminController({ api: adminApi(addMember) });
  await controller.addMember(GROUP_A, ALICE);
  expect(await controller.addMember(GROUP_A, BOB)).toBeNull();
  expect(addMember).toHaveBeenCalledTimes(1);
});

it('applies a late group A receipt only to its own group and leaves a newer group B request untouched', async () => {
  let resolveA!: (result: AddResult) => void;
  const addMember = vi.fn<GroupAdminApi['addMember']>()
    .mockImplementationOnce(() => new Promise(resolve => { resolveA = resolve; }))
    .mockRejectedValueOnce(new Error('receipt lost'))
    .mockImplementationOnce(() => new Promise(() => {}));
  const api = adminApi(addMember);
  const controller = new GroupAdminController({ api });
  await controller.loadMembers(GROUP_A);
  await controller.loadMembers(GROUP_B);
  const first = controller.addMember(GROUP_A, ALICE);
  await controller.addMember(GROUP_B, BOB);
  expect(controller.getSnapshot().addMembers[GROUP_B]).toMatchObject({ status: 'unknown', member: BOB });
  expect(await controller.addMember(GROUP_B, ALICE)).toBeNull();
  controller.dismissAddMemberState(GROUP_B);
  expect(controller.getSnapshot().addMembers[GROUP_B]).toBeUndefined();
  expect(controller.getSnapshot().addMembers[GROUP_A]).toMatchObject({ status: 'pending', member: ALICE });
  void controller.addMember(GROUP_B, ALICE);
  expect(addMember.mock.calls.map(([request]) => request.conversationId)).toEqual([GROUP_A, GROUP_B, GROUP_B]);
  const keys = addMember.mock.calls.map(([request]) => request.idempotencyKey);
  expect(new Set(keys).size).toBe(3);
  const receipt = addReceipt(GROUP_A, member(ALICE, 'Alice'));
  resolveA(receipt);
  expect(await first).toBe(receipt);
  expect(controller.getSnapshot().addMembers[GROUP_A]).toBeUndefined();
  expect(controller.getSnapshot().groups[GROUP_A]).toMatchObject({ detail: { members: receipt.members } });
  expect(controller.getSnapshot().groups[GROUP_B]).toMatchObject({ detail: { members: [owner] } });
  expect(controller.getSnapshot().addMembers[GROUP_B]).toMatchObject({ status: 'pending', member: ALICE });
});

it('keeps the add unresolved after a refused or failed read without resending the mutation', async () => {
  let directory = [alice];
  const method = 'conversations.get';
  const addMember = vi.fn<GroupAdminApi['addMember']>().mockRejectedValueOnce(new Error('receipt lost'));
  const api = adminApi(addMember);
  const getGroup = vi.spyOn(api, 'getGroup');
  const open = panelSession(api, async () => directory);
  const first = await open();
  await submit('Alice');
  expect(await screen.findByRole('button', { name: '放弃' })).toBeVisible();
  first.unmount();

  directory = [];
  await open();
  const verify = await screen.findByRole('button', { name: '核实结果' });
  getGroup.mockRejectedValueOnce(new MethodRefusedError(method, 'METHOD_NOT_FOUND'))
    .mockRejectedValueOnce(new DomainError('CONVERSATION_NOT_FOUND', 'gone', null, {
      method, dispatch: 'dispatched', requestId: null, status: 404, catalogDigest: null,
      attempts: 1, startedAt: 1, durationMs: 1,
    }));
  const before = getGroup.mock.calls.length;
  await userEvent.click(verify);
  expect(await screen.findByText(/结果未知/)).toBeVisible();
  await userEvent.click(await screen.findByRole('button', { name: '核实结果' }));
  expect(getGroup.mock.calls.slice(before)).toEqual([[GROUP_A], [GROUP_A]]);
  expect(addMember).toHaveBeenCalledTimes(1);
  expect(api.removeMember).not.toHaveBeenCalled();
  expect(await screen.findByText(/结果未知/)).toBeVisible();
});

it('uses a new operation key after dismissing an unknown add without a candidate row', async () => {
  let directory = [alice];
  const addMember = vi.fn<GroupAdminApi['addMember']>()
    .mockRejectedValueOnce(new Error('receipt lost'))
    .mockResolvedValueOnce(addReceipt(GROUP_A, member(ALICE, 'Alice')));
  const open = panelSession(adminApi(addMember), async () => directory);
  const first = await open();
  await submit('Alice');
  expect(await screen.findByRole('button', { name: '放弃' })).toBeVisible();
  first.unmount();

  directory = [];
  const second = await open();
  expect(screen.queryByRole('checkbox', { name: 'Alice' })).toBeNull();
  await userEvent.click(await screen.findByRole('button', { name: '放弃' }));
  expect(screen.queryByRole('button', { name: '核实结果' })).toBeNull();
  second.unmount();

  directory = [alice];
  await open();
  await submit('Alice');
  expect(await screen.findByRole('button', { name: '＋ 添加成员' })).toBeVisible();
  expect(addMember.mock.calls[1]?.[0]).toMatchObject({ conversationId: GROUP_A, member: ALICE });
  expect(addMember.mock.calls[1]?.[0].idempotencyKey).not.toBe(addMember.mock.calls[0]?.[0].idempotencyKey);
});

it.each(['undelivered', 'lost reply'])('G10 never advances a queued selection during repeated checks (%s)', async scenario => {
  let present = false;
  const addMember = vi.fn<GroupAdminApi['addMember']>()
    .mockImplementationOnce(async () => { present = scenario === 'lost reply'; throw new Error('receipt lost'); })
    .mockResolvedValueOnce(addReceipt(GROUP_A, member(BOB, 'Bob')));
  const api = adminApi(addMember, () => present ? [owner, member(ALICE, 'Alice')] : [owner]);
  const getGroup = vi.spyOn(api, 'getGroup');
  const open = panelSession(api, async () => [alice, bob]);
  const first = await open();
  await userEvent.click(await screen.findByRole('checkbox', { name: 'Alice' }));
  await userEvent.click(await screen.findByRole('checkbox', { name: 'Bob' }));
  await userEvent.click(screen.getByRole('button', { name: '下一步' }));
  await userEvent.click(screen.getByRole('button', { name: '确认添加' }));
  expect(await screen.findByRole('button', { name: '放弃' })).toBeVisible();
  expect(addMember.mock.calls.map(([request]) => request.member)).toEqual([ALICE]);
  for (let check = 0; check < 2; check++) {
    const verify = await screen.findByRole('button', { name: '核实结果' });
    const before = getGroup.mock.calls.length;
    await userEvent.click(verify);
    await waitFor(() => expect(getGroup.mock.calls.length).toBeGreaterThan(before));
    expect(getGroup).toHaveBeenLastCalledWith(GROUP_A);
    expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled();
    expect(addMember).toHaveBeenCalledTimes(1);
    expect(api.removeMember).not.toHaveBeenCalled();
  }
  await userEvent.click(screen.getByRole('button', { name: '放弃' }));
  expect(addMember).toHaveBeenCalledTimes(1);
  expect(screen.getByRole('checkbox', { name: 'Bob' })).not.toBeChecked();
  first.unmount();
  await open();
  expect(await screen.findByRole('checkbox', { name: 'Bob' })).not.toBeChecked();
  await submit('Bob');
  expect(addMember.mock.calls.map(([request]) => request.member)).toEqual([ALICE, BOB]);
  expect(addMember.mock.calls[1]?.[0].idempotencyKey).not.toBe(addMember.mock.calls[0]?.[0].idempotencyKey);
});
