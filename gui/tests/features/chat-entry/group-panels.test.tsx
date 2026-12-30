/**
 * Decision record (GUI rework P1 layer F, 2026-12-09; P1-plan §1.13–§1.16):
 * - jsdom evidence with hand-written ports only.
 */
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { overlapFirstAdd, overlaps } from '../group-journey/group-add-overlap';
import { conversationsModule } from '../../../src/app/routes/conversations';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import { DomainError, TransportError } from '../../../src/client';
import {
  GroupPanel,
  PersonPanel,
  useGroupPanel,
  usePersonPanel,
  type ConversationPorts,
} from '../../../src/features/chat';
import { GroupAdminController, type GroupAdminApi, type GroupDetail, type GroupMember, type MessageReadApi } from '../../../src/features/chat-channels';
import { expectUnavailableToast, renderWithNotifications } from '../../support/notify-harness';
import { OrgDomainProvider, createUnwiredGateway, UNWIRED_SNAPSHOT, type OrgDetail, type OrgDomainSource } from '../../../src/features/org';
import type { ObjectPanelSubject } from '../../../src/state/routes';

const GROUP_ID = 'g.panelgroupaaaaaaaaaaaaaaaa';
const OWNER = 'user:owner';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const RESEARCH_ID = 'a.researchaaaaaaaaaaaaaaaaaa';
const WRITER_ID = 'a.writeraaaaaaaaaaaaaaaaaaaa';

const DIAGNOSTICS = {
  method: 'conversations.title.set',
  requestId: 'req-1',
  status: null,
  dispatch: 'unknown' as const,
  catalogDigest: null,
  attempts: 1,
  startedAt: 1,
  durationMs: 5,
};

type TitleParams = { readonly conversationId: string; readonly title: string; readonly idempotencyKey: string };
type AddParams = { readonly conversationId: string; readonly member: string; readonly idempotencyKey: string };

function member(memberId: string, kind: 'user' | 'agent', displayName: string): GroupMember {
  return { memberId, kind, displayName, manager: memberId === OWNER, joinedAtMs: 1, addedBy: OWNER };
}

const BASE_MEMBERS = [member(OWNER, 'user', '我'), member('user:zhou', 'user', '小周'), member(WORKER_ID, 'agent', 'Worker')];

function detail(members: readonly GroupMember[] = BASE_MEMBERS, canManageMembers = true): GroupDetail {
  return { conversationId: GROUP_ID, title: '评审群', createdBy: OWNER, createdAtMs: 1, members, self: OWNER, canManageMembers };
}

function readApi(): MessageReadApi {
  return {
    query: async () => [],
    conversations: async () => ({ entries: [], groups: [], nextCursor: null, recordAvailable: true }),
    history: async () => ({ entries: [], nextCursor: null, recordAvailable: true }),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
}

function target(name: string, agentId: string) {
  const uri = `agent:owner:node:${name.toLowerCase()}`;
  return { targetKind: 'agent', targetUri: uri, actor: uri, deliverable: true, agentId, displayName: name };
}

function capabilities(api: Partial<GroupAdminApi>): GuiCapabilities {
  return {
    ...createWebGuiCapabilities(),
    messageRead: readApi(),
    chatTargets: async () => [target('Worker', WORKER_ID), target('Research', RESEARCH_ID), target('Writer', WRITER_ID)],
    groupAdmin: {
      createGroup: async () => { throw new Error('unused'); },
      getGroup: async () => detail(),
      addMember: async () => { throw new Error('unused'); },
      removeMember: async () => { throw new Error('unused'); },
      ...api,
    },
    chatSession: { actor: OWNER, generation: 'one' },
  };
}

interface HarnessProps {
  readonly currentOrgId?: string;
  readonly caps: GuiCapabilities;
  readonly ports?: Partial<ConversationPorts>;
  readonly openPanel?: (subject: ObjectPanelSubject | null) => void;
  readonly toast?: Parameters<typeof useGroupPanel>[0]['notify'];
}

function GroupHarness({ currentOrgId, caps, ports, openPanel = vi.fn(), toast = vi.fn() }: HarnessProps) {
  const view = useGroupPanel({ conversationId: GROUP_ID, currentOrgId, capabilities: caps, ports: ports as ConversationPorts | undefined,
    canCall: () => true, canChangeAvatar: false, navigate: vi.fn(), openPanel, notify: toast });
  return <GroupPanel {...view} />;
}

function PersonHarness({ caps, ports }: HarnessProps) {
  const view = usePersonPanel({ userId: 'zhou', capabilities: caps, ports: ports as ConversationPorts | undefined, openPanel: vi.fn() });
  return <PersonPanel {...view} />;
}

function titleResult(params: TitleParams) {
  return { conversationId: params.conversationId, title: params.title, operationId: params.idempotencyKey, replayed: false };
}

describe('conversation object panel registration', () => {
  it('owns both group and person panel slots without replacing the agent panel', () => {
    expect(conversationsModule.panels?.group).toBeTypeOf('function');
    expect(conversationsModule.panels?.person).toBeTypeOf('function');
    expect(conversationsModule.panels?.agent).toBeUndefined();
  });
});

describe('group panel members', () => {
  it.each([
    [OWNER, true],
    ['user:u.00000000-0000-4000-8000-000000000002', false],
    [RESEARCH_ID, false],
    ['user:', false],
  ] as const)('checks the authenticated owner for a paired session reading %s', async (self, canManage) => {
    const actor = 'u.00000000-0000-4000-8000-000000000001';
    const members = BASE_MEMBERS.map(row => row.manager ? { ...row, memberId: self } : row);
    const caps = capabilities({ getGroup: async () => ({ ...detail(members), self, createdBy: self }) });
    render(<GroupHarness caps={{ ...caps, pairedAccount: { owner: actor }, chatSession: { actor, generation: 'one' } }} />);
    await screen.findByText('3 位成员');
    expect(Boolean(screen.queryByRole('button', { name: '管理成员' }))).toBe(canManage);
  });

  it('lists members with their type and opens the agent or person panel on click', async () => {
    const openPanel = vi.fn();
    render(<GroupHarness caps={capabilities({})} openPanel={openPanel} />);
    expect(await screen.findByText('3 位成员')).toBeInTheDocument();
    const list = screen.getByRole('list', { name: '群聊成员' });
    fireEvent.click(within(list).getByRole('button', { name: /Worker/ }));
    expect(openPanel).toHaveBeenLastCalledWith({ kind: 'agent', agentId: WORKER_ID });
    fireEvent.click(within(list).getByRole('button', { name: /小周/ }));
    expect(openPanel).toHaveBeenLastCalledWith({ kind: 'person', userId: 'zhou' });
    fireEvent.click(screen.getByRole('button', { name: '关闭面板' }));
    expect(openPanel).toHaveBeenLastCalledWith(null);
  });

  it('offers unavailable feedback for missing title/avatar edits and separates ordinary member application from manager add', async () => {
    renderWithNotifications(<GroupHarness caps={capabilities({ getGroup: async () => detail(BASE_MEMBERS, false) })} />);
    await screen.findByText('3 位成员');
    expect(screen.queryByRole('button', { name: '管理成员' })).toBeNull();
    expect(screen.queryByRole('button', { name: '审批入群申请' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '申请带入 Agent' }));
    expectUnavailableToast('申请带入 Agent暂不可用。');
    fireEvent.click(screen.getByRole('button', { name: '关闭提示' }));

    fireEvent.click(screen.getByRole('button', { name: '编辑' }));
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    expectUnavailableToast('修改群聊名称暂不可用。');
  });

  it('shows a retryable error when the member read fails', async () => {
    let calls = 0;
    const getGroup = vi.fn(async () => {
      calls += 1;
      if (calls === 1) {
        throw new DomainError('INTERNAL', 'boom', null, { ...DIAGNOSTICS, method: 'conversations.get', dispatch: 'dispatched' });
      }
      return detail();
    });
    render(<GroupHarness caps={capabilities({ getGroup })} />);
    fireEvent.click(await screen.findByRole('button', { name: '重试' }));
    expect(await screen.findByText('3 位成员')).toBeInTheDocument();
  });

  it('lets the conversation owner toggle member publish whitelist and hides toggles for non-owners', async () => {
    const membersWithPublish = [
      { ...member(OWNER, 'user', '我'), canPublish: true },
      { ...member('user:zhou', 'user', '小周'), canPublish: false },
      { ...member(WORKER_ID, 'agent', 'Worker'), canPublish: false },
    ];
    const setMemberPublish = vi.fn(async (params: { conversationId: string; memberId: string; canPublish: boolean }) => params);
    const ownerCaps = capabilities({
      getGroup: async () => detail(membersWithPublish, true),
      setMemberPublish,
    } as Partial<GroupAdminApi>);
    const { unmount } = render(<GroupHarness caps={ownerCaps} />);
    await screen.findByText('3 位成员');
    const workerSwitch = screen.getByRole('switch', { name: '允许 Worker 发布动态' });
    expect(workerSwitch).toHaveAttribute('aria-checked', 'false');
    fireEvent.click(workerSwitch);
    await waitFor(() => expect(setMemberPublish).toHaveBeenCalledWith({
      conversationId: GROUP_ID,
      memberId: WORKER_ID,
      canPublish: true,
    }));
    await waitFor(() => expect(workerSwitch).toHaveAttribute('aria-checked', 'true'));
    unmount();

    const nonOwnerCaps = capabilities({
      getGroup: async () => ({ ...detail(membersWithPublish, false), self: 'user:zhou' }),
      setMemberPublish,
    } as Partial<GroupAdminApi>);
    render(<GroupHarness caps={nonOwnerCaps} />);
    await screen.findByText('3 位成员');
    expect(screen.queryByRole('switch', { name: /发布动态/ })).toBeNull();
  });
});

describe('group panel title edit', () => {
  it('shows CALLER_NOT_AUTHORIZED under the input and keeps the typed name', async () => {
    const setTitle = vi.fn(async (_params: TitleParams): Promise<ReturnType<typeof titleResult>> => {
      throw new DomainError('CALLER_NOT_AUTHORIZED', 'not owner', null, { ...DIAGNOSTICS, dispatch: 'dispatched' });
    });
    render(<GroupHarness caps={capabilities({})} ports={{ setTitle }} />);
    fireEvent.click(await screen.findByRole('button', { name: '编辑' }));
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '新名字' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    expect(await screen.findByText('只有群主可以改群名')).toBeInTheDocument();
    expect(screen.getByLabelText('群聊名称')).toHaveValue('新名字');
  });

  it.each([
    ['domain dispatch unknown', new DomainError('SUBMIT_OUTCOME_UNKNOWN', 'unknown', null, DIAGNOSTICS)],
    ['answered undecidable commit', new DomainError('SUBMIT_OUTCOME_UNKNOWN', 'unknown', { commitState: 'unknown' }, { ...DIAGNOSTICS, dispatch: 'dispatched' })],
    ['daemon unavailable', new DomainError('DAEMON_UNAVAILABLE', 'unavailable', null, { ...DIAGNOSTICS, dispatch: 'dispatched' })],
    ['transport disconnect', new TransportError('network', 'DAEMON_UNAVAILABLE', 'dropped', DIAGNOSTICS)],
  ])('reconfirms %s with the same title and key', async (_label, failure) => {
    const keys: string[] = [];
    const setTitle = vi.fn(async (params: TitleParams) => {
      keys.push(params.idempotencyKey);
      if (keys.length === 1) throw failure;
      return titleResult(params);
    });
    render(<GroupHarness caps={capabilities({})} ports={{ setTitle }} />);
    fireEvent.click(await screen.findByRole('button', { name: '编辑' }));
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: ' 新名字 ' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    expect(await screen.findByText('结果未知')).toBeInTheDocument();
    expect(screen.getByLabelText('群聊名称')).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: '重新确认' }));
    expect(await screen.findByRole('button', { name: '编辑' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '新名字' })).toBeInTheDocument();
    expect(keys).toHaveLength(2);
    expect(keys[0]).toBe(keys[1]);
    expect(setTitle.mock.calls.map(([params]) => params.title)).toEqual(['新名字', '新名字']);
  });

  it('toasts an empty name without sending', async () => {
    const setTitle = vi.fn(async (params: TitleParams) => titleResult(params));
    const toast = vi.fn();
    render(<GroupHarness caps={capabilities({})} ports={{ setTitle }} toast={toast} />);
    fireEvent.click(await screen.findByRole('button', { name: '编辑' }));
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '   ' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    expect(toast).toHaveBeenCalledWith({ tone: 'warning', text: '先给群聊起个名字' });
    expect(setTitle).not.toHaveBeenCalled();
  });
});

describe('group panel add members', () => {
  it.each(['closed', 'account changed'])('stops a confirmed add during the final read when the panel is %s', async reason => {
    let finish!: (group: GroupDetail) => void;
    const read = new Promise<GroupDetail>(resolve => { finish = resolve; });
    const getGroup = vi.fn<GroupAdminApi['getGroup']>()
      .mockResolvedValueOnce(detail()).mockReturnValueOnce(read).mockResolvedValue(detail());
    const addMember = vi.fn<GroupAdminApi['addMember']>();
    const caps = capabilities({ getGroup, addMember });
    const view = render(<GroupHarness caps={caps} />);
    fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Research' }));
    fireEvent.click(screen.getByRole('button', { name: '下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '确认添加' }));
    expect(getGroup).toHaveBeenCalledTimes(2);
    if (reason === 'closed') view.unmount();
    else view.rerender(<GroupHarness caps={{ ...caps, chatSession: { actor: 'user:other', generation: 'two' } }} />);
    await act(async () => { finish(detail()); await read; });
    expect(addMember).not.toHaveBeenCalled();
  });

  it('keeps earlier additions and verifies an unknown add without resubmitting', async () => {
    const calls: { member: string; key: string }[] = [];
    let current = [...BASE_MEMBERS];
    const addMember = vi.fn(async (params: AddParams) => {
      calls.push({ member: params.member, key: params.idempotencyKey });
      if (params.member === WRITER_ID && calls.filter(row => row.member === WRITER_ID).length === 1) {
        throw new TransportError('network', 'DAEMON_UNAVAILABLE', 'dropped', { ...DIAGNOSTICS, method: 'conversations.members.add' });
      }
      current = [...current, member(params.member, 'agent', params.member === WRITER_ID ? 'Writer' : 'Research')];
      return { conversationId: GROUP_ID, members: current, entryId: null };
    });
    const getGroup = vi.fn(async () => detail(current));
    render(<GroupHarness caps={capabilities({ addMember, getGroup })} />);
    fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    const research = await screen.findByRole('checkbox', { name: 'Research' });
    expect(screen.queryByRole('checkbox', { name: 'Worker' })).toBeNull();
    fireEvent.click(research);
    fireEvent.click(screen.getByRole('checkbox', { name: 'Writer' }));
    fireEvent.click(screen.getByRole('button', { name: '下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '确认添加' }));

    expect(await screen.findByRole('button', { name: '放弃' })).toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: 'Research' })).toBeNull();
    expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled();

    const before = getGroup.mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: '核实结果' }));
    await waitFor(() => expect(getGroup).toHaveBeenCalledTimes(before + 1));
    expect(screen.getByText('4 位成员')).toBeVisible();
    expect(screen.getByText('结果未知。')).toBeVisible();
    expect(calls.map(row => row.member)).toEqual([RESEARCH_ID, WRITER_ID]);
    expect(calls[0]?.key).not.toBe(calls[1]?.key);
  });

  it('stops on a refusal, offers only 放弃, and does not send the remaining selection', async () => {
    const addMember = vi.fn(async (_params: AddParams): Promise<{ conversationId: string; members: GroupMember[]; entryId: null }> => {
      throw new DomainError('AGENT_NOT_FOUND', 'gone', null, { ...DIAGNOSTICS, method: 'conversations.members.add', dispatch: 'dispatched' });
    });
    render(<GroupHarness caps={capabilities({ addMember })} />);
    fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Research' }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Writer' }));
    fireEvent.click(screen.getByRole('button', { name: '下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '确认添加' }));
    expect(await screen.findByRole('button', { name: '放弃' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重试' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '放弃' }));
    expect(addMember).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('checkbox', { name: 'Research' })).not.toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'Writer' })).toBeChecked();
  });

  it('starts one add run and leaves the edit view alone when a member receipt arrives', async () => {
    type AddResult = Awaited<ReturnType<GroupAdminApi['addMember']>>;
    let complete!: (value: AddResult) => void;
    const addMember = vi.fn<GroupAdminApi['addMember']>(() => new Promise(resolve => { complete = resolve; }));
    const add = vi.spyOn(GroupAdminController.prototype, 'addMember');
    try {
      const caps = capabilities({ addMember });
      const ports = { setTitle: async (params: TitleParams) => titleResult(params) } as ConversationPorts;
      const { result } = renderHook(() => useGroupPanel({ conversationId: GROUP_ID, capabilities: caps, ports,
        canCall: () => true, canChangeAvatar: false, navigate: vi.fn(), openPanel: vi.fn(), notify: vi.fn() }));
      await waitFor(() => expect(result.current.actions.onAdd).toBeDefined());
      act(() => { result.current.actions.onAdd?.(); });
      act(() => {
        result.current.actions.onToggle(RESEARCH_ID, true);
        result.current.actions.onToggle(WRITER_ID, true);
      });
      act(() => { result.current.actions.onReviewSelected(); });
      const submit = result.current.actions.onConfirm;
      act(() => { submit(); submit(); });
      await waitFor(() => expect(add).toHaveBeenCalledTimes(1));
      act(() => { result.current.actions.onBack(); });
      act(() => { result.current.actions.onEdit?.(); });
      await act(async () => {
        complete({ conversationId: GROUP_ID, members: [...BASE_MEMBERS, member(RESEARCH_ID, 'agent', 'Research')], entryId: null });
      });
      expect(result.current.model.view).toBe('edit');
      expect(addMember.mock.calls.map(([params]) => params.member)).toEqual([RESEARCH_ID]);
    } finally {
      add.mockRestore();
    }
  });

  it('says everyone is already in the group when no candidate is left', async () => {
    const everyone = [...BASE_MEMBERS, member(RESEARCH_ID, 'agent', 'Research'), member(WRITER_ID, 'agent', 'Writer')];
    render(<GroupHarness caps={capabilities({ getGroup: async () => detail(everyone) })} />);
    fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    expect(await screen.findByText('所有成员都已在群里')).toBeInTheDocument();
  });
});

function groupDirectory(verified: () => boolean, authorityDevice = true, initiallyCached = false, verifySelf = true,
  extraPeople: NonNullable<OrgDetail['people']> = []) {
  const orgId = 'group-desk';
  const makeDetail = (): OrgDetail => ({
    people: [
      { id: OWNER, account: 'owner', isMe: true, displayName: '本人', source: 'orgfs', role: 'owner', sync: 'synced',
        ...(verifySelf ? { chatTargetId: 'user:u.ou_aaaaaaaaaaaaaaaa' } : {}), machineIds: [], agentIds: [] },
      { id: 'user:bob', account: 'bob', isMe: false, displayName: '小鲍', source: 'orgfs', role: 'member', sync: 'synced',
        ...(verified() ? { chatTargetId: 'user:u.ou_bbbbbbbbbbbbbbbb' } : {}), machineIds: [], agentIds: [] },
      ...extraPeople,
    ],
    agents: [], machines: [], spaces: [], files: {}, trash: {}, config: null, routes: null, stats: null, updatedAt: null,
  });
  const reads = vi.fn();
  const source: OrgDomainSource = {
    initial: {
      ...UNWIRED_SNAPSHOT, currentOrgId: orgId, status: 'ready',
      orgs: [{ id: orgId, name: '案头', spaceId: 'space-desk', kind: 'work', role: 'owner', lifecycle: 'active',
        authorityDevice, ownerLabel: null, deviceCount: 2, parentId: null, tailnetId: 'net' }],
      details: initiallyCached ? { [orgId]: makeDetail() } : {},
    },
    createGateway: store => ({
      ...createUnwiredGateway(),
      async loadOrgDetail(id) {
        await reads(id);
        store.update(previous => ({ ...previous, details: { [id]: makeDetail() } }));
        return { kind: 'ok', value: undefined };
      },
    }),
  };
  return { source, reads };
}

describe('organization members on existing root groups', () => {
  it.each(['cancel', 'switch', 'close', 'submit'])('releases dialog reads and ignores the stale action after %s', async stage => {
    const addMember = vi.fn(async () => ({
      conversationId: GROUP_ID, members: [...BASE_MEMBERS, member(WRITER_ID, 'agent', 'Writer')], entryId: 'added',
    }));
    const caps = capabilities({ addMember });
    const observe = GroupAdminController.prototype.observeMemberReads;
    const live = new Set<ReturnType<typeof observe>>();
    const spy = vi.spyOn(GroupAdminController.prototype, 'observeMemberReads').mockImplementation(
      function (this: GroupAdminController, ...args) {
        const read = observe.apply(this, args);
        live.add(read);
        return { pending: read.pending, stop: () => { live.delete(read); return read.stop(); } };
      },
    );
    try {
      const { result, rerender, unmount } = renderHook((conversationId: string) => useGroupPanel({
        conversationId, capabilities: caps, ports: undefined, canCall: () => true, canChangeAvatar: false,
        navigate: vi.fn(), openPanel: vi.fn(), notify: vi.fn(),
      }), { initialProps: GROUP_ID });
      await waitFor(() => expect(result.current.actions.onAdd).toBeDefined());
      act(() => { result.current.actions.onAdd?.(); });
      await waitFor(() => expect(result.current.model.add.candidates.some(row => row.id === WRITER_ID)).toBe(true));
      act(() => { result.current.actions.onToggle(WRITER_ID, true); });
      act(() => { result.current.actions.onReviewSelected(); });
      expect(result.current.model.confirm?.kind).toBe('add');
      const stale = result.current.actions.onConfirm;
      if (stage === 'switch') rerender('g.othergroupaaaaaaaaaaaaaaaa');
      if (stage === 'cancel') act(() => { result.current.actions.onCancelConfirm(); });
      if (stage === 'close') unmount();
      if (stage === 'submit') await act(async () => { stale(); });
      await act(async () => { stale(); });
      expect(addMember).toHaveBeenCalledTimes(stage === 'submit' ? 1 : 0);
      expect(live.size).toBe(0);
    } finally {
      spy.mockRestore();
    }
  });

  it.each([
    ['小鲍', 'org/group-desk/user:bob', member('user:bob', 'user', '小鲍')],
    ['Writer', WRITER_ID, member(WRITER_ID, 'agent', 'Writer')],
  ] as const)('invalidates the old dialog for %s when both reads finish before confirmation', async (name, reference, target) => {
    const { source } = groupDirectory(() => true, true, true);
    const members = [...BASE_MEMBERS];
    const getGroup = vi.fn(async () => detail([...members]));
    const addMember = vi.fn(async ({ member: requested }: AddParams) => {
      if (requested === reference) members.push(target);
      return { conversationId: GROUP_ID, members: [...members], entryId: 'added' };
    });
    const load = vi.spyOn(GroupAdminController.prototype, 'loadMembers');
    try {
      const caps = capabilities({ addMember, getGroup });
      render(<OrgDomainProvider source={source}><GroupHarness caps={caps} /></OrgDomainProvider>);
      fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
      fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
      const choice = (label: string) => screen.getByRole('checkbox', { name: label });
      const next = () => screen.getByRole('button', { name: '下一步' });
      const confirm = () => screen.getByRole('button', { name: '确认添加' });
      await waitFor(() => expect(choice(name)).toBeEnabled());
      fireEvent.click(choice('Research'));
      fireEvent.click(choice(name));
      fireEvent.click(next());
      const stale = confirm();
      const controller = load.mock.contexts[0];
      if (!(controller instanceof GroupAdminController)) throw new Error('Expected the panel controller');
      const refresh = () => controller.loadMembers(GROUP_ID, { background: true });
      await act(async () => {
        let release!: () => void;
        const snapshot = detail([...members, target]);
        getGroup.mockReturnValueOnce(new Promise<GroupDetail>(resolve => { release = () => resolve(snapshot); }));
        const older = refresh();
        expect((await refresh())?.members).toEqual(BASE_MEMBERS);
        release();
        expect(await older).toBeNull();
      });
      await act(async () => { fireEvent.click(stale); });
      expect(addMember).not.toHaveBeenCalled();
      expect(stale).not.toBeInTheDocument();
      expect(choice('Research')).not.toBeChecked();
      expect(choice(name)).not.toBeChecked();
      expect(next()).toBeDisabled();
      fireEvent.click(choice(name));
      fireEvent.click(next());
      await act(async () => { fireEvent.click(confirm()); });
      expect(addMember.mock.calls.map(([request]) => request.member)).toEqual([reference]);
      expect(screen.getByText('4 位成员')).toBeVisible();
    } finally {
      load.mockRestore();
    }
  });

  it.each(['dialog', 'read', 'receipt', 'background', 'prior', 'prior-pending', ...overlaps])('stops when a later person joined and left the group (%s)', async stage => {
    const { source } = groupDirectory(() => true, true, true);
    const bob = member('user:bob', 'user', '小鲍');
    const members = [...BASE_MEMBERS];
    let present = false;
    const roster = () => present ? [...members, bob] : [...members];
    const getGroup = vi.fn(async () => detail(roster()));
    let release!: () => void;
    const paused = new Promise<void>(resolve => { release = resolve; });
    const addMember = vi.fn(async ({ member: reference }: AddParams) => {
      if (reference === RESEARCH_ID) {
        if (stage === 'background') await paused;
        members.push(member(RESEARCH_ID, 'agent', 'Research'));
        present = stage === 'receipt';
      }
      const receipt = roster();
      present = false;
      return { conversationId: GROUP_ID, members: receipt, entryId: 'added' };
    });
    const load = vi.spyOn(GroupAdminController.prototype, 'loadMembers');
    const complete = overlapFirstAdd(stage, detail([...members, bob]), read => getGroup.mockReturnValueOnce(read));
    try {
      const caps = capabilities({ addMember, getGroup });
      render(<OrgDomainProvider source={source}><GroupHarness caps={caps} /></OrgDomainProvider>);
      fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
      fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
      const choice = (name: string) => screen.getByRole('checkbox', { name });
      await waitFor(() => expect(choice('小鲍')).toBeEnabled());
      for (const name of ['Research', 'Writer', '小鲍']) fireEvent.click(choice(name));
      fireEvent.click(screen.getByRole('button', { name: '下一步' }));
      const confirm = screen.getByRole('button', { name: '确认添加' });
      const controller = load.mock.contexts[0];
      if (!(controller instanceof GroupAdminController)) throw new Error('Expected the panel controller');
      const refresh = () => controller.loadMembers(GROUP_ID, { background: true });
      const joinAndLeave = async () => {
        present = true;
        expect((await refresh())?.members).toContainEqual(bob);
        present = false;
        await refresh();
      };
      if (stage === 'read') getGroup.mockResolvedValueOnce(detail([...members, bob]));
      if (stage === 'dialog') await act(joinAndLeave);
      let finishPrior: (() => void) | undefined;
      if (stage === 'prior' || stage === 'prior-pending') {
        const snapshot = detail([...members, bob]);
        getGroup.mockReturnValueOnce(new Promise<GroupDetail>(resolve => { finishPrior = () => resolve(snapshot); }));
        const older = refresh();
        await act(async () => { await refresh(); });
        if (stage === 'prior') getGroup.mockImplementationOnce(async () => {
          finishPrior?.();
          await older;
          return detail(roster());
        });
      }
      await act(async () => { fireEvent.click(confirm); });
      await act(async () => { finishPrior?.(); });
      if (stage === 'background') {
        expect(addMember).toHaveBeenCalledTimes(1);
        await act(async () => { await joinAndLeave(); release(); });
      }
      const sent = ['receipt', 'background', ...overlaps].includes(stage);
      expect(addMember.mock.calls.map(([params]) => params.member)).toEqual(sent ? [RESEARCH_ID] : []);
      await act(async () => { await refresh(); });
      expect(screen.getByText(sent ? '4 位成员' : '3 位成员')).toBeVisible();
      expect(choice('Writer')).not.toBeChecked();
      expect(choice('小鲍')).not.toBeChecked();
      expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled();
    } finally {
      await act(async () => { await complete?.(); });
      load.mockRestore();
    }
  });


  it.each(['dialog', 'read', 'receipt', 'unknown', 'batched'])('does not revive an invalidated queue after the identity returns (%s)', async stage => {
    const { source } = groupDirectory(() => true, true, true);
    const missing = groupDirectory(() => false, true, true).source.initial;
    let publish!: (verified: boolean) => void;
    const directory: OrgDomainSource = {
      ...source,
      createGateway(store) {
        publish = verified => store.update(() => verified ? source.initial : missing);
        return source.createGateway(store);
      },
    };
    let release!: () => void;
    const paused = new Promise<void>(resolve => { release = resolve; });
    let holdRead = false;
    const members = [...BASE_MEMBERS];
    const getGroup = vi.fn(async () => {
      if (holdRead) await paused;
      return detail([...members]);
    });
    const addMember = vi.fn(async (params: AddParams) => {
      if (params.member === RESEARCH_ID) {
        await paused;
        if (stage === 'unknown') {
          throw new TransportError('network', 'DAEMON_UNAVAILABLE', 'dropped', { ...DIAGNOSTICS, method: 'conversations.members.add' });
        }
        members.push(member(RESEARCH_ID, 'agent', 'Research'));
      }
      return { conversationId: GROUP_ID, members: [...members], entryId: 'added' };
    });
    const caps = capabilities({ addMember, getGroup });
    render(<OrgDomainProvider source={directory}><GroupHarness caps={caps} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    const choice = (name: string) => screen.getByRole('checkbox', { name });
    await waitFor(() => expect(choice('小鲍')).toBeEnabled());
    for (const name of ['Research', 'Writer', '小鲍']) fireEvent.click(choice(name));
    fireEvent.click(screen.getByRole('button', { name: '下一步' }));
    const submit = screen.getByRole('button', { name: '确认添加' });
    if (stage === 'dialog') {
      act(() => { publish(false); publish(true); });
      expect(screen.queryByRole('dialog')).toBeNull();
      await act(async () => { release(); fireEvent.click(submit); });
      expect(addMember).not.toHaveBeenCalled();
      for (const name of ['Research', 'Writer', '小鲍']) expect(choice(name)).not.toBeChecked();
      expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled();
      return;
    }
    holdRead = stage === 'read';
    const before = getGroup.mock.calls.length;
    fireEvent.click(submit);
    if (holdRead) await waitFor(() => expect(getGroup).toHaveBeenCalledTimes(before + 1));
    else await waitFor(() => expect(addMember).toHaveBeenCalledTimes(1));
    if (stage === 'batched') {
      act(() => { publish(false); publish(true); });
    } else {
      act(() => publish(false));
      expect(choice('小鲍')).toBeDisabled();
      act(() => publish(true));
    }
    await act(async () => { release(); });
    if (stage === 'unknown') {
      const reads = getGroup.mock.calls.length;
      fireEvent.click(await screen.findByRole('button', { name: '核实结果' }));
      await waitFor(() => expect(getGroup).toHaveBeenCalledTimes(reads + 1));
      expect(screen.getByText('结果未知。')).toBeVisible();
    }
    expect(addMember.mock.calls.map(([params]) => params.member)).toEqual(holdRead ? [] : [RESEARCH_ID]);
    expect(choice('小鲍')).not.toBeChecked();
    expect(choice('Writer')).not.toBeChecked();
    expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled();
    if (stage === 'receipt') {
      expect(screen.getByText('4 位成员')).toBeVisible();
      fireEvent.click(choice('小鲍'));
      fireEvent.click(screen.getByRole('button', { name: '下一步' }));
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '确认添加' })); });
      expect(addMember.mock.calls.map(([params]) => params.member)).toEqual([RESEARCH_ID, 'org/group-desk/user:bob']);
    }
  });

  it.each([
    ['dialog', 'changed'], ['dialog', 'missing'],
    ['submit', 'changed'], ['submit', 'missing'],
    ['queue', 'changed'], ['queue', 'missing'],
    ['receipt', 'changed'], ['receipt', 'missing'],
    ['interleaved', 'changed'], ['interleaved', 'missing'],
  ])('stops before a different or unverified identity on the same account and the rest of the queue (%s, %s)', async (stage, change) => {
    const queued = stage === 'queue' || stage === 'receipt' || stage === 'interleaved';
    const people: NonNullable<OrgDetail['people']>[number][] = [{
      id: 'user:alice', account: 'alice', displayName: 'Alice', isMe: false, source: 'orgfs', role: 'member',
      sync: 'synced', chatTargetId: 'user:u.ou_cccccccccccccccc', machineIds: [], agentIds: [],
    }];
    const replace = () => {
      people[0] = { ...people[0], chatTargetId: change === 'changed' ? 'user:u.ou_dddddddddddddddd' : undefined };
    };
    const { source } = groupDirectory(() => true, true, false, true, people);
    let refresh!: () => Promise<unknown>;
    const directory: OrgDomainSource = {
      ...source,
      createGateway(store) {
        const gateway = source.createGateway(store);
        refresh = () => gateway.loadOrgDetail('group-desk');
        return gateway;
      },
    };
    const members = [...BASE_MEMBERS];
    const addMember = vi.fn(async ({ member: reference }: AddParams) => {
      if (reference === 'org/group-desk/user:bob') {
        members.push(member('user:bob', 'user', '小鲍'));
        replace();
        if (stage === 'receipt' || stage === 'interleaved') await refresh();
      }
      return { conversationId: GROUP_ID, members: [...members], entryId: 'added' };
    });
    const caps = capabilities({ addMember, getGroup: async () => detail([...members]) });
    render(<OrgDomainProvider source={directory}><GroupHarness caps={caps} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    const choice = (name: string) => screen.getByRole('checkbox', { name });
    await waitFor(() => expect(choice('Alice')).toBeEnabled());
    if (queued) fireEvent.click(choice('小鲍'));
    const rest = stage === 'interleaved' ? ['Writer', 'Alice'] : ['Alice', 'Writer'];
    for (const name of rest) fireEvent.click(choice(name));
    fireEvent.click(screen.getByRole('button', { name: '下一步' }));
    const submit = await screen.findByRole('button', { name: '确认添加' });
    if (!queued) replace();
    if (stage === 'dialog') {
      await act(async () => { await refresh(); });
      expect(screen.queryByRole('dialog')).toBeNull();
    }
    await act(async () => { fireEvent.click(submit); });
    expect(addMember.mock.calls.map(([params]) => params.member)).toEqual(queued ? ['org/group-desk/user:bob'] : []);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled();
    expect(choice('Writer')).not.toBeChecked();
  });

  it.each([
    { name: 'Alice', accounts: ['alice-east', 'alice-west'] },
    { name: '联系人 · e1bb', accounts: ['u.00000000-0000-4000-8000-00000001e1bb', 'u.00000000-0000-4000-8000-00000002e1bb'] },
  ])('distinguishes two people named $name through filtering, selection and confirmation', async ({ name, accounts }) => {
    const [first, second] = accounts;
    const { source } = groupDirectory(() => true, true, false, true, accounts.map((account, index) => ({
      id: `user:${account}`, account, displayName: account.startsWith('u.') ? account : name,
      chatTargetId: `user:u.ou_ccccccccccccccc${index}`, isMe: false, source: 'orgfs', role: 'member', sync: 'synced',
      machineIds: [], agentIds: [],
    })));
    const addMember = vi.fn(async (_params: AddParams) => ({
      conversationId: GROUP_ID, members: [...BASE_MEMBERS, member(`user:${second}`, 'user', name)], entryId: null,
    }));
    render(<OrgDomainProvider source={source}><GroupHarness caps={capabilities({ addMember })} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    const choices = within(await screen.findByRole('list', { name: '待添加成员' }));
    const choice = (account: string) => choices.getByRole('checkbox', { name: `${name} @${account}` });
    await waitFor(() => expect(choice(first)).toBeEnabled());
    expect(choices.getAllByText(name)).toHaveLength(2);
    for (const account of accounts) {
      expect(choices.getByText(`成员 · @${account}`)).toBeVisible();
      expect(choice(account)).toBeEnabled();
    }
    fireEvent.click(choice(first));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: `@${second}` } });
    expect(choices.getAllByText(name)).toHaveLength(1);
    fireEvent.click(choice(second));
    const selected = within(screen.getByRole('region', { name: '已选成员' }));
    expect(selected.getByText(`${name} @${second}`)).toBeVisible();
    fireEvent.click(selected.getByRole('button', { name: `移除 ${name} @${first}` }));
    fireEvent.click(screen.getByRole('button', { name: '下一步' }));
    const dialog = within(await screen.findByRole('dialog'));
    expect(dialog.getByText(`@${second}`)).toBeVisible();
    expect(dialog.queryByText(`@${first}`)).toBeNull();
    fireEvent.click(dialog.getByRole('button', { name: '取消' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByRole('list', { name: '待添加成员' })).toBeNull();
    expect(screen.getByText('3 位成员')).toBeVisible();
    expect(addMember).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    const reopen = (account: string) => screen.getByRole('checkbox', { name: `${name} @${account}` });
    await waitFor(() => expect(reopen(second)).toBeEnabled());
    expect(reopen(first)).not.toBeChecked();
    expect(reopen(second)).not.toBeChecked();
    expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled();
    fireEvent.click(reopen(second));
    fireEvent.click(screen.getByRole('button', { name: '下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '确认添加' }));
    expect(await screen.findByText('4 位成员')).toBeVisible();
    expect(addMember.mock.calls.map(([params]) => params.member)).toEqual([`org/group-desk/user:${second}`]);
    expect(screen.getByRole('button', { name: `移除 ${name} @${second}` })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    expect(await screen.findByRole('checkbox', { name: `${name} @${first}` })).toBeVisible();
    expect(screen.queryByRole('checkbox', { name: `${name} @${second}` })).toBeNull();
  });

  it('stops the existing group queue when another read replaced both snapshots', async () => {
    const { source } = groupDirectory(() => true);
    let replaced = false;
    const directory: OrgDomainSource = { ...source, createGateway(store) {
      const gateway = source.createGateway(store);
      return { ...gateway, async loadOrgDetail(id, check) {
        const result = await gateway.loadOrgDetail(id);
        if (!replaced) return result;
        store.update(state => ({ ...state, orgs: state.orgs?.map(row => ({ ...row })) ?? [] }));
        if (check && 'requireApplied' in check) return { kind: 'skipped', message: '' };
        return result;
      } };
    } };
    const addMember = vi.fn(async (_params: AddParams) => ({
      conversationId: GROUP_ID, members: [...BASE_MEMBERS, member('user:bob', 'user', '小鲍')], entryId: 'added',
    }));
    render(<OrgDomainProvider source={directory}><GroupHarness caps={capabilities({ addMember })} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    const bob = await screen.findByRole('checkbox', { name: '小鲍' });
    await waitFor(() => expect(bob).toBeEnabled());
    fireEvent.click(bob);
    fireEvent.click(screen.getByRole('checkbox', { name: 'Writer' }));
    fireEvent.click(screen.getByRole('button', { name: '下一步' }));
    replaced = true;
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '确认添加' })); });
    expect(addMember).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled();
  });

  it('loads the selected organization on opening, searches by account and submits one scoped reference', async () => {
    const { source, reads } = groupDirectory(() => true);
    const addMember = vi.fn(async (_params: AddParams) => ({
      conversationId: GROUP_ID, members: [...BASE_MEMBERS, member('user:bob', 'user', '小鲍')], entryId: null,
    }));
    render(<OrgDomainProvider source={source}><GroupHarness caps={capabilities({ addMember })} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    fireEvent.change(await screen.findByRole('searchbox'), { target: { value: 'bob' } });
    fireEvent.click(await screen.findByRole('checkbox', { name: '小鲍' }));
    expect(reads.mock.calls).toEqual([['group-desk']]);
    expect(addMember).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '确认添加' }));
    expect(await screen.findByText('4 位成员')).toBeTruthy();
    expect(addMember.mock.calls.map(([params]) => params.member)).toEqual(['org/group-desk/user:bob']);
    expect(reads.mock.calls).toEqual([['group-desk'], ['group-desk']]);
  });

  it('explains missing verification and reloads without granting admission or replaying a selection', async () => {
    let verified = false;
    const { source, reads } = groupDirectory(() => verified, true, true);
    const addMember = vi.fn();
    render(<OrgDomainProvider source={source}><GroupHarness caps={capabilities({ addMember })} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    expect(await screen.findByRole('checkbox', { name: '小鲍' })).toBeDisabled();
    expect(screen.getByText(/尚未核验，请重新读取组织成员。.*联系组织所有者核对入组账号/)).toBeTruthy();
    expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled();
    verified = true;
    fireEvent.click(screen.getByRole('button', { name: '重新读取组织成员' }));
    await waitFor(() => expect(screen.getByRole('checkbox', { name: '小鲍' })).toBeEnabled());
    expect(reads).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled();
    expect(addMember).not.toHaveBeenCalled();
  });

  it('keeps local agents available when this device cannot admit remote users', async () => {
    const { source } = groupDirectory(() => true, false, true);
    render(<OrgDomainProvider source={source}><GroupHarness caps={capabilities({})} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    expect(await screen.findByRole('checkbox', { name: '小鲍' })).toBeDisabled();
    expect(await screen.findByRole('checkbox', { name: 'Research' })).toBeEnabled();
    expect(screen.getByText(/组织所有者/)).toBeTruthy();
  });

  it('disables cached members on a failed read and never replays a cleared selection', async () => {
    const { source, reads } = groupDirectory(() => true, true, true);
    const addMember = vi.fn();
    render(<OrgDomainProvider source={source}><GroupHarness caps={capabilities({ addMember })} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    const choice = () => screen.getByRole('checkbox', { name: '小鲍' });
    await waitFor(() => expect(choice()).toBeEnabled());
    fireEvent.click(choice());
    expect(screen.getByRole('button', { name: '下一步' })).toBeEnabled();
    reads.mockRejectedValueOnce(new Error('offline'));
    fireEvent.click(screen.getByRole('button', { name: '重新读取组织成员' }));
    expect(await screen.findByText(/暂时无法读取组织成员/)).toBeTruthy();
    expect(choice()).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: '重新读取组织成员' }));
    await waitFor(() => expect(choice()).toBeEnabled());
    expect(choice()).not.toBeChecked();
    expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled();
    expect(addMember).not.toHaveBeenCalled();
  });

  it('keeps verified peers disabled when the owner has no verified account', async () => {
    const { source } = groupDirectory(() => true, true, true, false);
    render(<OrgDomainProvider source={source}><GroupHarness caps={capabilities({})} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    expect(await screen.findByText(/尚未核验/)).toBeTruthy();
    expect(screen.getByRole('checkbox', { name: '小鲍' })).toBeDisabled();
  });

  it('does not carry a checked name into another organization', async () => {
    const { source, reads } = groupDirectory(() => true, true, true);
    const [desk] = source.initial.orgs!;
    const two = { ...source, initial: { ...source.initial, orgs: [desk, { ...desk, id: 'other', name: '另一组织' }] } };
    const addMember = vi.fn();
    const caps = capabilities({ addMember });
    const panel = (id: string) =>
      <OrgDomainProvider source={two}><GroupHarness currentOrgId={id} caps={caps} /></OrgDomainProvider>;
    const { rerender } = render(panel('group-desk'));
    fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    const choice = () => screen.getByRole('checkbox', { name: '小鲍' });
    await waitFor(() => expect(choice()).toBeEnabled());
    fireEvent.click(choice());
    expect(screen.getByRole('button', { name: '下一步' })).toBeEnabled();
    rerender(panel('other'));
    expect(await screen.findByText(/另一组织/)).toBeTruthy();
    await waitFor(() => expect(choice()).toBeEnabled());
    expect(reads.mock.calls).toEqual([['group-desk'], ['other']]);
    expect(choice()).not.toBeChecked();
    expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled();
    expect(addMember).not.toHaveBeenCalled();
  });

  it('states the search scope and a recovery action for a missing account', async () => {
    const { source } = groupDirectory(() => true, true, true);
    render(<OrgDomainProvider source={source}><GroupHarness caps={capabilities({})} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    fireEvent.change(await screen.findByRole('searchbox'), { target: { value: 'unlisted' } });
    expect(await screen.findByText('没有匹配的成员')).toBeTruthy();
    expect(screen.getByText(/案头/)).toBeTruthy();
    expect(screen.getByRole('button', { name: '重新读取组织成员' })).toBeEnabled();
  });
});

describe('person panel', () => {
  function profile(verified: boolean, userId = 'bob') {
    const { source } = groupDirectory(() => verified, true, true);
    const navigate = vi.fn();
    const close = vi.fn();
    const chatShell = { currentOrgId: 'group-desk', navigate, openPopover: vi.fn(), closePopover: vi.fn(),
      setCurrentOrgId: vi.fn(), popover: null, toast: vi.fn() };
    const model = { userId, name: '小鲍', avatar: { kind: 'person' as const, name: '小鲍' }, presence: null, rows: [] };
    render(<OrgDomainProvider source={source}>
      <PersonPanel model={model} actions={{ onClose: close }} chatShell={chatShell} />
    </OrgDomainProvider>);
    return { navigate, close };
  }

  it('F07.03 #3438 opens only the verified member address from the profile, with the current organization', () => {
    const { navigate, close } = profile(true);
    fireEvent.click(screen.getByRole('button', { name: '发消息' }));
    expect(navigate).toHaveBeenCalledExactlyOnceWith({ page: 'chat', targetUri: 'user:u.ou_bbbbbbbbbbbbbbbb', orgId: 'group-desk' });
    expect(close).toHaveBeenCalledOnce();
  });

  it('F07.03 #3438 does not construct a destination for an unverified account', () => {
    const { navigate } = profile(false);
    expect(screen.getByText(/成员身份尚未核验/)).toBeVisible();
    expect(screen.queryByRole('button', { name: '发消息' })).toBeNull();
    expect(navigate).not.toHaveBeenCalled();
  });

  it('F07.03 hides the private chat action on my own profile', () => {
    profile(true, 'owner');
    expect(screen.queryByRole('button', { name: '发消息' })).toBeNull();
  });

  it('names the person from the admitted people directory and draws no edit entry', async () => {
    const person = { createdAtMs: 0, updatedAtMs: 0, userKey: 'fixture-person', displayName: '小周',
      nickname: null, realName: null, owner: 'zhou', kind: 'member' as const };
    render(<PersonHarness caps={capabilities({})} ports={{ people: async () => [person] }} />);
    expect(await screen.findByRole('heading', { name: '小周' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '编辑' })).toBeNull();
  });

  it('falls back to the owner when no source names the person', () => {
    render(<PersonHarness caps={capabilities({})} />);
    expect(screen.getByRole('heading', { name: 'zhou' })).toBeInTheDocument();
  });
});
