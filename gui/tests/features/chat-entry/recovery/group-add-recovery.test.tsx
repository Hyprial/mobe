import { fireEvent, screen, within } from '@testing-library/react';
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
  const addMember = vi.fn<GroupAdminApi['addMember']>()
    .mockRejectedValueOnce(new Error('receipt lost'))
    .mockResolvedValueOnce(addReceipt(GROUP_A, member(ALICE, 'Alice')));
  const targetLabel = scenario === 'empty' ? ALICE : 'Alice';
  const chatTargets: Targets = async () => {
    if (!reopened) return [scenario === 'empty' ? target(ALICE, 'Alice', ALICE) : alice];
    if (scenario === 'joined') return [alice];
    if (scenario === 'removed') return [bob];
    if (scenario === 'error') throw new Error('directory unavailable');
    if (scenario === 'loading') return new Promise(() => {});
    return [];
  };
  const open = panelSession(adminApi(addMember, groupMembers), chatTargets);
  const first = await open();
  await submit(targetLabel);
  const row = screen.getByRole('checkbox', { name: targetLabel }).closest('li')!;
  expect(await within(row).findByRole('button', { name: '重试' })).toBeEnabled();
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
  fireEvent.click(recovery.getByRole('button', { name: '重试' }));
  expect(await screen.findByRole('button', { name: '＋ 添加成员' })).toBeInTheDocument();
  expect(addMember.mock.calls[1]).toEqual(addMember.mock.calls[0]);
});

it('keeps the original group A request after a successful add in group B', async () => {
  const addMember = vi.fn<GroupAdminApi['addMember']>()
    .mockRejectedValueOnce(new Error('receipt lost'))
    .mockResolvedValueOnce(addReceipt(GROUP_B, member(BOB, 'Bob')))
    .mockResolvedValueOnce(addReceipt(GROUP_A, member(ALICE, 'Alice')));
  const open = panelSession(adminApi(addMember), async () => [alice, bob]);
  const first = await open();
  await submit('Alice');
  expect(await screen.findByRole('button', { name: '放弃' })).toBeVisible();
  first.unmount();

  const second = await open(GROUP_B);
  expect(screen.queryByRole('button', { name: '放弃' })).toBeNull();
  await submit('Bob');
  expect(await screen.findByRole('button', { name: '＋ 添加成员' })).toBeVisible();
  expect(addMember.mock.calls[1]?.[0]).toMatchObject({ conversationId: GROUP_B, member: BOB });
  second.unmount();

  await open();
  fireEvent.click(await screen.findByRole('button', { name: '重试' }));
  expect(await screen.findByRole('button', { name: '＋ 添加成员' })).toBeVisible();
  expect(addMember.mock.calls[2]).toEqual(addMember.mock.calls[0]);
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

it('keeps fallback recovery until a retry is dispatched and explicitly rejected', async () => {
  let directory = [alice];
  const method = 'conversations.members.add';
  const addMember = vi.fn<GroupAdminApi['addMember']>()
    .mockRejectedValueOnce(new Error('receipt lost'))
    .mockRejectedValueOnce(new MethodRefusedError(method, 'METHOD_NOT_FOUND'))
    .mockRejectedValueOnce(new DomainError('AGENT_NOT_FOUND', 'gone', null, {
      method, dispatch: 'dispatched', requestId: null, status: 404, catalogDigest: null,
      attempts: 1, startedAt: 1, durationMs: 1,
    }));
  const open = panelSession(adminApi(addMember), async () => directory);
  const first = await open();
  await submit('Alice');
  expect(await screen.findByRole('button', { name: '放弃' })).toBeVisible();
  first.unmount();

  directory = [];
  await open();
  await userEvent.click(await screen.findByRole('button', { name: '重试' }));
  expect(await screen.findByText('结果未知。')).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: '重试' }));
  expect(await screen.findByText(/找不到这个 Agent/)).toBeVisible();
  expect(screen.queryByRole('button', { name: '重试' })).toBeNull();
  expect(addMember.mock.calls).toEqual([addMember.mock.calls[0], addMember.mock.calls[0], addMember.mock.calls[0]]);
  await userEvent.click(screen.getByRole('button', { name: '放弃' }));
  expect(screen.queryByText(/找不到这个 Agent/)).toBeNull();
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
  expect(screen.queryByRole('button', { name: '重试' })).toBeNull();
  second.unmount();

  directory = [alice];
  await open();
  await submit('Alice');
  expect(await screen.findByRole('button', { name: '＋ 添加成员' })).toBeVisible();
  expect(addMember.mock.calls[1]?.[0]).toMatchObject({ conversationId: GROUP_A, member: ALICE });
  expect(addMember.mock.calls[1]?.[0].idempotencyKey).not.toBe(addMember.mock.calls[0]?.[0].idempotencyKey);
});

it('retries the unknown add with its own key before continuing the queued selection', async () => {
  const addMember = vi.fn<GroupAdminApi['addMember']>()
    .mockRejectedValueOnce(new Error('receipt lost'))
    .mockResolvedValueOnce(addReceipt(GROUP_A, member(ALICE, 'Alice')))
    .mockResolvedValueOnce(addReceipt(GROUP_A, member(BOB, 'Bob')));
  const open = panelSession(adminApi(addMember), async () => [alice, bob]);
  await open();
  await userEvent.click(await screen.findByRole('checkbox', { name: 'Alice' }));
  await userEvent.click(await screen.findByRole('checkbox', { name: 'Bob' }));
  await userEvent.click(screen.getByRole('button', { name: '下一步' }));
  await userEvent.click(screen.getByRole('button', { name: '确认添加' }));
  expect(await screen.findByRole('button', { name: '放弃' })).toBeVisible();
  expect(addMember).toHaveBeenCalledTimes(1);
  await userEvent.click(screen.getByRole('button', { name: '重试' }));
  expect(await screen.findByRole('button', { name: '＋ 添加成员' })).toBeVisible();
  expect(addMember.mock.calls.map(([request]) => request.member)).toEqual([ALICE, ALICE, BOB]);
  const [first, second, third] = addMember.mock.calls.map(([request]) => request.idempotencyKey);
  expect(second).toBe(first);
  expect(third).not.toBe(first);
});
