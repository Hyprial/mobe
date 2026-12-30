/**
 * Decision record (#2433): the group panel manages members in two confirmed steps. The cases count requests, because
 * checking, continuing and cancelling must send none, and read the members back after a removal without an answer.
 */
import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../../src/app/capabilities';
import { DomainError } from '../../../../src/client';
import { GroupPanel, useGroupPanel } from '../../../../src/features/chat';
import { GroupAdminController, type GroupAdminApi, type GroupMember } from '../../../../src/features/chat-channels';
import { renderWithNotifications } from '../../../support/notify-harness';

const GROUP_A = 'g.aaaaaaaaaaaaaaaaaaaa';
const GROUP_B = 'g.bbbbbbbbbbbbbbbbbbbb';
const SELF = 'user:owner';
const ALICE = 'user:alice';
const CODE = 'a.codeaaaaaaaaaaaaaaaaaaaaa';
const HELPER = 'a.helperaaaaaaaaaaaaaaaaaaa';
const ADD = '＋ 添加成员';

type Mutation = Awaited<ReturnType<GroupAdminApi['removeMember']>>;

function member(memberId: string, displayName: string): GroupMember {
  return { memberId, displayName, kind: memberId.startsWith('user:') ? 'user' : 'agent', manager: memberId === SELF, addedBy: SELF, joinedAtMs: 1 };
}

const owner = member(SELF, 'Owner');
const alice = member(ALICE, 'Alice');
const code = member(CODE, 'Code');

function target(agentId: string, name: string) {
  const uri = `agent:owner:node:${name.toLowerCase()}`;
  return { targetKind: 'agent', targetUri: uri, actor: uri, deliverable: true, agentId, displayName: name };
}

interface Setup {
  readonly members?: (id: string) => readonly GroupMember[] | Promise<readonly GroupMember[]>;
  readonly canManage?: boolean;
  readonly authorized?: () => boolean;
  readonly addMember?: GroupAdminApi['addMember'];
  readonly removeMember?: GroupAdminApi['removeMember'];
}

function session({ members = () => [owner, code, alice], canManage = true, authorized = () => true,
  addMember = vi.fn(), removeMember = vi.fn() }: Setup) {
  const api: GroupAdminApi = {
    getGroup: async conversationId => ({
      conversationId, title: conversationId === GROUP_A ? '服务群' : '另一个群', createdBy: SELF, createdAtMs: 1,
      self: canManage ? SELF : ALICE, canManageMembers: canManage && authorized(), members: await members(conversationId),
    }),
    addMember, removeMember, createGroup: vi.fn(),
  };
  const caps: GuiCapabilities = {
    ...createWebGuiCapabilities(), groupAdmin: api, chatTargets: async () => [target(HELPER, 'Helper'), target('a.writeraaaaaaaaaaaaaaaaaaa', 'Writer')],
  };
  function Panel({ id, canCall }: { readonly id: string; readonly canCall: (method: string) => boolean }) {
    const view = useGroupPanel({
      conversationId: id, capabilities: caps, ports: undefined, canCall, canChangeAvatar: false,
      navigate: vi.fn(), openPanel: vi.fn(), notify: vi.fn(),
    });
    return <GroupPanel {...view} />;
  }
  return (id = GROUP_A, canCall: (method: string) => boolean = () => true) => renderWithNotifications(<Panel id={id} canCall={canCall} />);
}

const click = async (name: string | RegExp) => userEvent.click(await screen.findByRole('button', { name }));

async function askRemoval(name = 'Alice') {
  await click('管理成员');
  await click(`移除 ${name}`);
  return screen.findByRole('dialog');
}

const lost = () => new Error('receipt lost');

function refusal() {
  return new DomainError('INVALID_ARGUMENT', 'refused', {}, {
    method: 'conversations.members.remove', requestId: 'r-1', status: 400, dispatch: 'dispatched',
    catalogDigest: 'd', attempts: 1, startedAt: 1, durationMs: 1,
  });
}

it('sends nothing while choosing or cancelling, then adds only the checked member once', async () => {
  const addMember = vi.fn<GroupAdminApi['addMember']>(async ({ conversationId }) => ({
    conversationId, entryId: 'e-1', members: [owner, code, alice, member(HELPER, 'Helper')],
  }));
  session({ addMember })();
  await click('管理成员');
  await click(ADD);
  expect(await screen.findByRole('checkbox', { name: 'Helper' })).not.toBeChecked();
  expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled();
  await userEvent.click(screen.getByRole('checkbox', { name: 'Helper' }));
  expect(screen.getByRole('checkbox', { name: 'Writer' })).not.toBeChecked();
  await click('下一步');
  const dialog = await screen.findByRole('dialog');
  expect(within(dialog).getByText(/服务群/)).toBeVisible();
  expect(within(dialog).getByText('Helper')).toBeVisible();
  expect(within(dialog).queryByText('Writer')).toBeNull();
  await userEvent.click(within(dialog).getByRole('button', { name: '取消' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(screen.getByRole('button', { name: ADD })).toBeVisible();
  expect(screen.queryByRole('checkbox', { name: 'Helper' })).toBeNull();
  expect(screen.getByText('3 位成员')).toBeVisible();
  expect(addMember).not.toHaveBeenCalled();

  await click(ADD);
  const helper = await screen.findByRole('checkbox', { name: 'Helper' });
  expect(helper).not.toBeChecked();
  expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled();
  await userEvent.click(helper);

  await click('下一步');
  await click('确认添加');
  expect(await screen.findByText('4 位成员')).toBeVisible();
  expect(addMember).toHaveBeenCalledTimes(1);
  expect(addMember.mock.calls[0]?.[0]).toMatchObject({ conversationId: GROUP_A, member: HELPER });
});

it('names the group, the account and the consequence, and removes only after confirmation', async () => {
  const removeMember = vi.fn<GroupAdminApi['removeMember']>(async ({ conversationId }) => ({ conversationId, entryId: 'e-1', members: [owner, code] }));
  session({ removeMember })();
  const dialog = await askRemoval();
  expect(dialog).toHaveTextContent('服务群');
  expect(within(dialog).getByText('@alice')).toBeVisible();
  expect(within(dialog).getByText('移除后无法在本群发言，仍保留组织成员身份。')).toBeVisible();
  await userEvent.click(within(dialog).getByRole('button', { name: '取消' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(removeMember).not.toHaveBeenCalled();
  expect(screen.getByText('3 位成员')).toBeVisible();

  await click('移除 Alice');
  await click('确认移除');
  expect(await screen.findByText('2 位成员')).toBeVisible();
  expect(removeMember).toHaveBeenCalledTimes(1);
  expect(removeMember.mock.calls[0]?.[0]).toMatchObject({ conversationId: GROUP_A, memberId: ALICE });
  expect(screen.queryByRole('button', { name: '移除 Alice' })).toBeNull();
});

it('names the right account on the removal button and dialog when two members share a name', async () => {
  const other = member('user:other', 'Alice');
  const removeMember = vi.fn<GroupAdminApi['removeMember']>(async ({ conversationId }) => ({
    conversationId, entryId: 'e-1', members: [owner, alice],
  }));
  session({ members: () => [owner, alice, other], removeMember })();
  const dialog = await askRemoval('Alice @other');
  expect(within(dialog).getByText('@other')).toBeVisible();
  expect(within(dialog).queryByText('@alice')).toBeNull();
  await click('确认移除');
  expect(await screen.findByText('2 位成员')).toBeVisible();
  expect(removeMember.mock.calls.map(([params]) => params.memberId)).toEqual([other.memberId]);
});

it('does not promise an organisation membership when an Agent is removed', async () => {
  session({})();
  const dialog = await askRemoval('Code');
  expect(within(dialog).getByText('移除后无法在本群发言。')).toBeVisible();
});

it('offers no removal for the owner and no entry to an ordinary member', async () => {
  const view = session({})();
  await click('管理成员');
  expect(await screen.findByRole('button', { name: '移除 Code' })).toBeEnabled();
  expect(screen.queryByRole('button', { name: '移除 Owner' })).toBeNull();
  view.unmount();
  session({ canManage: false })();
  expect(await screen.findByText('3 位成员')).toBeVisible();
  expect(screen.queryByRole('button', { name: /管理成员|添加成员|移除/ })).toBeNull();
});

it('keeps adding available when only the removal method is not served', async () => {
  session({})(GROUP_A, method => method !== 'conversations.members.remove');
  await click('管理成员');
  expect(await screen.findByRole('button', { name: ADD })).toBeEnabled();
  expect(screen.queryByRole('button', { name: /移除/ })).toBeNull();
});

it('explains a refused removal on the member row and keeps the member', async () => {
  session({ removeMember: vi.fn(async () => { throw refusal(); }) })();
  await askRemoval();
  await click('确认移除');
  const alert = await screen.findByRole('alert');
  expect(alert.closest('li')).toContainElement(screen.getByRole('button', { name: '移除 Alice' }));
  expect(screen.getByText('3 位成员')).toBeVisible();
  expect(within(alert).queryByRole('button', { name: '重试' })).toBeNull();
});

it('G24 keeps an unanswered removal locked even when the first read no longer lists the member', async () => {
  let present = true;
  const removeMember = vi.fn<GroupAdminApi['removeMember']>()
    .mockImplementationOnce(async () => { present = false; throw lost(); });
  const members = vi.fn((_id: string) => present ? [owner, code, alice] : [owner, code]);
  const addMember = vi.fn<GroupAdminApi['addMember']>();
  session({ members, removeMember, addMember })();
  await askRemoval();
  await click('确认移除');
  expect(await screen.findByText('Alice 已不在群里。')).toBeVisible();
  expect(screen.getByText('2 位成员')).toBeVisible();
  expect(screen.getByRole('button', { name: '移除 Code' })).toBeDisabled();
  expect(screen.queryByRole('button', { name: '重试' })).toBeNull();
  for (let check = 0; check < 2; check++) {
    const before = members.mock.calls.length;
    await click('核实结果');
    await waitFor(() => expect(members.mock.calls.length).toBeGreaterThan(before));
    expect(members).toHaveBeenLastCalledWith(GROUP_A);
    expect(removeMember).toHaveBeenCalledTimes(1);
    expect(addMember).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '移除 Code' })).toBeDisabled();
    expect(screen.getByRole('button', { name: ADD })).toBeDisabled();
    expect(screen.getByText(/结果未知/)).toBeVisible();
  }
});

it.each(['still listed', 'unreadable'])('keeps an unanswered removal unknown across reopening and another group (%s)', async scenario => {
  let fail = false;
  const removeMember = vi.fn<GroupAdminApi['removeMember']>()
    .mockImplementationOnce(async () => { fail = scenario === 'unreadable'; throw lost(); })
    .mockResolvedValueOnce({ conversationId: GROUP_B, entryId: 'e-b', members: [owner, code] } satisfies Mutation);
  const members = vi.fn((_id: string) => { if (fail) throw new Error('offline'); return [owner, code, alice]; });
  const open = session({ members, removeMember });
  const first = open();
  await askRemoval();
  await click('确认移除');
  expect(await screen.findByText('结果未知。')).toBeVisible();
  expect(screen.getByText('3 位成员')).toBeVisible();
  expect(screen.getByRole('button', { name: '移除 Code' })).toBeDisabled();
  first.unmount();
  fail = false;

  const second = open(GROUP_B);
  await askRemoval();
  expect(screen.queryByText('结果未知。')).toBeNull();
  await click('确认移除');
  expect(await screen.findByText('2 位成员')).toBeVisible();
  second.unmount();

  open();
  expect(await screen.findByText('移除 Alice')).toBeVisible();
  expect(removeMember.mock.calls.map(([request]) => request.conversationId)).toEqual([GROUP_A, GROUP_B]);
  const before = members.mock.calls.length;
  await click('核实结果');
  await waitFor(() => expect(members.mock.calls.length).toBeGreaterThan(before));
  expect(members).toHaveBeenLastCalledWith(GROUP_A);
  expect(screen.getByText('3 位成员')).toBeVisible();
  expect(removeMember).toHaveBeenCalledTimes(2);
  expect(screen.getByText(/结果未知/)).toBeVisible();
});

it('G24 leaves a rejoined account untouched until it is selected and confirmed again', async () => {
  let current = alice;
  const removeMember = vi.fn<GroupAdminApi['removeMember']>()
    .mockRejectedValueOnce(lost())
    .mockResolvedValueOnce({ conversationId: GROUP_A, entryId: 'e-a', members: [owner, code] });
  const members = vi.fn((_id: string) => [owner, code, current]);
  const open = session({ members, removeMember });
  const first = open();
  await askRemoval();
  await click('确认移除');
  expect(await screen.findByText('结果未知。')).toBeVisible();
  first.unmount();
  current = { ...alice, joinedAtMs: alice.joinedAtMs + 1 };
  const second = open();
  const verify = await screen.findByRole('button', { name: '核实结果' });
  const before = members.mock.calls.length;
  await userEvent.click(verify);
  await waitFor(() => expect(members.mock.calls.length).toBeGreaterThan(before));
  expect(members).toHaveBeenLastCalledWith(GROUP_A);
  expect(screen.getByText('3 位成员')).toBeVisible();
  expect(removeMember).toHaveBeenCalledTimes(1);
  await click('放弃');
  second.unmount();
  open();
  await askRemoval();
  expect(removeMember).toHaveBeenCalledTimes(1);
  await click('确认移除');
  expect(await screen.findByText('2 位成员')).toBeVisible();
  expect(removeMember).toHaveBeenCalledTimes(2);
  expect(removeMember.mock.calls[1]?.[0].idempotencyKey).not.toBe(removeMember.mock.calls[0]?.[0].idempotencyKey);
});

it.each(['rejoined', 'absent', 'missing timestamp', 'read failed'])('G24 rechecks eligibility on confirmation before writing (%s)', async scenario => {
  let stale = false;
  const members = vi.fn(() => {
    if (!stale) return [owner, code, alice];
    if (scenario === 'read failed') throw new Error('offline');
    if (scenario === 'absent') return [owner, code];
    const joinedAtMs = scenario === 'missing timestamp' ? Number.NaN : alice.joinedAtMs + 1;
    return [owner, code, { ...alice, joinedAtMs }];
  });
  const removeMember = vi.fn<GroupAdminApi['removeMember']>();
  session({ members, removeMember })();
  await askRemoval();
  stale = true;
  const before = members.mock.calls.length;
  await click('确认移除');
  await waitFor(() => expect(members.mock.calls.length).toBeGreaterThan(before));
  expect(removeMember).not.toHaveBeenCalled();
  expect(screen.queryByRole('dialog')).toBeNull();
});

it('runs one member operation at a time in a group', async () => {
  const removeMember = vi.fn<GroupAdminApi['removeMember']>();
  const addMember = vi.fn<GroupAdminApi['addMember']>(async () => { throw lost(); });
  session({ addMember, removeMember })();
  await click('管理成员');
  await click(ADD);
  await userEvent.click(await screen.findByRole('checkbox', { name: 'Helper' }));
  await click('下一步');
  await click('确认添加');
  expect(await screen.findByText('结果未知。')).toBeVisible();
  await click('返回');
  expect(await screen.findByText(/添加 Helper 的结果未知/)).toBeVisible();
  expect(screen.getByRole('button', { name: '移除 Alice' })).toBeDisabled();
  expect(removeMember).not.toHaveBeenCalled();
});

it('closes a pending removal after the creator loses management authority', async () => {
  let authorized = true;
  const removeMember = vi.fn<GroupAdminApi['removeMember']>();
  const load = vi.spyOn(GroupAdminController.prototype, 'loadMembers');
  try {
    session({ authorized: () => authorized, removeMember })();
    await askRemoval();
    authorized = false;
    const controller = load.mock.contexts[0] as GroupAdminController;
    await act(async () => { await controller.loadMembers(GROUP_A, { background: true }); });
    expect(controller.getSnapshot().groups[GROUP_A]).toMatchObject({
      status: 'ready', detail: { self: SELF, canManageMembers: false, members: [owner, code, alice] },
    });
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(removeMember).not.toHaveBeenCalled();
    expect(screen.getByText('3 位成员')).toBeVisible();
    expect(screen.queryByRole('button', { name: /管理成员|移除 Alice/ })).toBeNull();
  } finally {
    load.mockRestore();
  }
});

it('stops an old removal if its final read completes after the panel closes', async () => {
  let finish!: (rows: readonly GroupMember[]) => void;
  const read = new Promise<readonly GroupMember[]>(resolve => { finish = resolve; });
  const members = vi.fn<NonNullable<Setup['members']>>().mockReturnValueOnce([owner, code, alice]).mockReturnValueOnce(read);
  const removeMember = vi.fn<GroupAdminApi['removeMember']>();
  const view = session({ members, removeMember })();
  await askRemoval();
  await click('确认移除');
  expect(members).toHaveBeenCalledTimes(2);
  view.unmount();
  await act(async () => { finish([owner, code, alice]); await read; });
  expect(removeMember).not.toHaveBeenCalled();
});

it.each(['left', 'rejoined'])('closes the confirmation on a background membership change (%s)', async scenario => {
  let present = true;
  const removeMember = vi.fn<GroupAdminApi['removeMember']>();
  const load = vi.spyOn(GroupAdminController.prototype, 'loadMembers');
  try {
    const next = scenario === 'left' ? [owner, code] : [owner, code, { ...alice, joinedAtMs: alice.joinedAtMs + 1 }];
    session({ members: () => present ? [owner, code, alice] : next, removeMember })();
    await askRemoval();
    present = false;
    const controller = load.mock.contexts[0] as GroupAdminController;
    await act(async () => { await controller.loadMembers(GROUP_A, { background: true }); });
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(removeMember).not.toHaveBeenCalled();
    expect(screen.getByText(`${next.length} 位成员`)).toBeVisible();
  } finally {
    load.mockRestore();
  }
});
