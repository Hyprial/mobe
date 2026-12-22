/**
 * Decision record (GUI rework P1 layer F, 2026-12-09; P1-plan §1.13–§1.16):
 * - Pins the group panel (members, member click target, edit and add entries gated by port and permission), the
 *   group title write (in-place refusal, unknown result reconfirmed with the same key), sequential member adds
 *   (partial failure kept on its row, 重试 reusing the key, 放弃 clearing it) and the person panel name source.
 * - jsdom evidence with hand-written ports only.
 */
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import type { AgentsApi } from '../../../src/features/agents';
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
  readonly legacy?: boolean;
  readonly currentOrgId?: string;
  readonly caps: GuiCapabilities;
  readonly ports?: Partial<ConversationPorts>;
  readonly openPanel?: (subject: ObjectPanelSubject | null) => void;
  readonly toast?: Parameters<typeof useGroupPanel>[0]['notify'];
}

function GroupHarness({ currentOrgId, caps, ports, legacy, openPanel = vi.fn(), toast = vi.fn() }: HarnessProps) {
  const view = useGroupPanel({ conversationId: GROUP_ID, currentOrgId, capabilities: caps, ports: ports as ConversationPorts | undefined,
    canCall: method => !legacy || method !== 'conversations.reception', canChangeAvatar: false, navigate: vi.fn(), openPanel, notify: toast });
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
    expect(screen.queryByRole('button', { name: '＋ 添加成员' })).toBeNull();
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
  it('lists only non-members and keeps an unknown add on its row until 重试 reuses the key', async () => {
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
    render(<GroupHarness caps={capabilities({ addMember })} />);
    fireEvent.click(await screen.findByRole('button', { name: '＋ 添加成员' }));
    const research = await screen.findByRole('switch', { name: 'Research' });
    expect(screen.queryByRole('switch', { name: 'Worker' })).toBeNull();
    fireEvent.click(research);
    fireEvent.click(screen.getByRole('switch', { name: 'Writer' }));
    fireEvent.click(screen.getByRole('button', { name: '添加' }));

    expect(await screen.findByRole('button', { name: '放弃' })).toBeInTheDocument();
    expect(screen.queryByRole('switch', { name: 'Research' })).toBeNull();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(await screen.findByText('5 位成员')).toBeInTheDocument();
    const writerCalls = calls.filter(row => row.member === WRITER_ID);
    expect(writerCalls).toHaveLength(2);
    expect(writerCalls[0]?.key).toBe(writerCalls[1]?.key);
    expect(calls.map(row => row.member)).toEqual([RESEARCH_ID, WRITER_ID, WRITER_ID]);
  });

  it('stops on a refusal, offers only 放弃, and does not send the remaining selection', async () => {
    const addMember = vi.fn(async (_params: AddParams): Promise<{ conversationId: string; members: GroupMember[]; entryId: null }> => {
      throw new DomainError('AGENT_NOT_FOUND', 'gone', null, { ...DIAGNOSTICS, method: 'conversations.members.add', dispatch: 'dispatched' });
    });
    render(<GroupHarness caps={capabilities({ addMember })} />);
    fireEvent.click(await screen.findByRole('button', { name: '＋ 添加成员' }));
    fireEvent.click(await screen.findByRole('switch', { name: 'Research' }));
    fireEvent.click(screen.getByRole('switch', { name: 'Writer' }));
    fireEvent.click(screen.getByRole('button', { name: '添加' }));
    expect(await screen.findByRole('button', { name: '放弃' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重试' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '放弃' }));
    expect(addMember).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('switch', { name: 'Research' })).toHaveAttribute('aria-checked', 'false');
    expect(screen.getByRole('switch', { name: 'Writer' })).toHaveAttribute('aria-checked', 'true');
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
      const submit = result.current.actions.onAddSelected;
      act(() => { submit(); submit(); });
      expect(add).toHaveBeenCalledTimes(1);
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
    fireEvent.click(await screen.findByRole('button', { name: '＋ 添加成员' }));
    expect(await screen.findByText('所有成员都已在群里')).toBeInTheDocument();
  });
});

function groupDirectory(verified: () => boolean, authorityDevice = true, initiallyCached = false, verifySelf = true) {
  const orgId = 'group-desk';
  const makeDetail = (): OrgDetail => ({
    people: [
      { id: OWNER, account: 'owner', isMe: true, displayName: '本人', source: 'orgfs', role: 'owner', sync: 'synced',
        ...(verifySelf ? { chatTargetId: 'user:u.ou_aaaaaaaaaaaaaaaa' } : {}), machineIds: [], agentIds: [] },
      { id: 'user:bob', account: 'bob', isMe: false, displayName: '小鲍', source: 'orgfs', role: 'member', sync: 'synced',
        ...(verified() ? { chatTargetId: 'user:u.ou_bbbbbbbbbbbbbbbb' } : {}), machineIds: [], agentIds: [] },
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
  it('loads the selected organization on opening, searches by account and submits one scoped reference', async () => {
    const { source, reads } = groupDirectory(() => true);
    const addMember = vi.fn(async (_params: AddParams) => ({
      conversationId: GROUP_ID, members: [...BASE_MEMBERS, member('user:bob', 'user', '小鲍')], entryId: null,
    }));
    render(<OrgDomainProvider source={source}><GroupHarness caps={capabilities({ addMember })} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '＋ 添加成员' }));
    fireEvent.change(await screen.findByRole('searchbox'), { target: { value: 'bob' } });
    fireEvent.click(await screen.findByRole('switch', { name: '小鲍' }));
    expect(reads.mock.calls).toEqual([['group-desk']]);
    expect(addMember).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '添加' }));
    expect(await screen.findByText('4 位成员')).toBeTruthy();
    expect(addMember.mock.calls.map(([params]) => params.member)).toEqual(['org/group-desk/user:bob']);
  });

  it('explains missing verification and reloads without granting admission or replaying a selection', async () => {
    let verified = false;
    const { source, reads } = groupDirectory(() => verified, true, true);
    const addMember = vi.fn();
    render(<OrgDomainProvider source={source}><GroupHarness caps={capabilities({ addMember })} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '＋ 添加成员' }));
    expect(await screen.findByRole('switch', { name: '小鲍' })).toBeDisabled();
    expect(screen.getByText(/尚未核验，请重新读取组织成员。.*联系组织所有者核对入组账号/)).toBeTruthy();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    verified = true;
    fireEvent.click(screen.getByRole('button', { name: '重新读取组织成员' }));
    await waitFor(() => expect(screen.getByRole('switch', { name: '小鲍' })).toBeEnabled());
    expect(reads).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    expect(addMember).not.toHaveBeenCalled();
  });

  it('keeps local agents available when this device cannot admit remote users', async () => {
    const { source } = groupDirectory(() => true, false, true);
    render(<OrgDomainProvider source={source}><GroupHarness caps={capabilities({})} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '＋ 添加成员' }));
    expect(await screen.findByRole('switch', { name: '小鲍' })).toBeDisabled();
    expect(await screen.findByRole('switch', { name: 'Research' })).toBeEnabled();
    expect(screen.getByText(/组织所有者/)).toBeTruthy();
  });

  it('disables cached members on a failed read and never replays a cleared selection', async () => {
    const { source, reads } = groupDirectory(() => true, true, true);
    const addMember = vi.fn();
    render(<OrgDomainProvider source={source}><GroupHarness caps={capabilities({ addMember })} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '＋ 添加成员' }));
    const choice = () => screen.getByRole('switch', { name: '小鲍' });
    await waitFor(() => expect(choice()).toBeEnabled());
    fireEvent.click(choice());
    expect(screen.getByRole('button', { name: '添加' })).toBeEnabled();
    reads.mockRejectedValueOnce(new Error('offline'));
    fireEvent.click(screen.getByRole('button', { name: '重新读取组织成员' }));
    expect(await screen.findByText(/暂时无法读取组织成员/)).toBeTruthy();
    expect(choice()).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: '重新读取组织成员' }));
    await waitFor(() => expect(choice()).toBeEnabled());
    expect(choice()).not.toBeChecked();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    expect(addMember).not.toHaveBeenCalled();
  });

  it('keeps verified peers disabled when the owner has no verified account', async () => {
    const { source } = groupDirectory(() => true, true, true, false);
    render(<OrgDomainProvider source={source}><GroupHarness caps={capabilities({})} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '＋ 添加成员' }));
    expect(await screen.findByText(/尚未核验/)).toBeTruthy();
    expect(screen.getByRole('switch', { name: '小鲍' })).toBeDisabled();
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
    fireEvent.click(await screen.findByRole('button', { name: '＋ 添加成员' }));
    const choice = () => screen.getByRole('switch', { name: '小鲍' });
    await waitFor(() => expect(choice()).toBeEnabled());
    fireEvent.click(choice());
    expect(screen.getByRole('button', { name: '添加' })).toBeEnabled();
    rerender(panel('other'));
    expect(await screen.findByText(/另一组织/)).toBeTruthy();
    await waitFor(() => expect(choice()).toBeEnabled());
    expect(reads.mock.calls).toEqual([['group-desk'], ['other']]);
    expect(choice()).not.toBeChecked();
    expect(screen.getByRole('button', { name: '添加' })).toBeDisabled();
    expect(addMember).not.toHaveBeenCalled();
  });

  it('states the search scope and a recovery action for a missing account', async () => {
    const { source } = groupDirectory(() => true, true, true);
    render(<OrgDomainProvider source={source}><GroupHarness caps={capabilities({})} /></OrgDomainProvider>);
    fireEvent.click(await screen.findByRole('button', { name: '＋ 添加成员' }));
    fireEvent.change(await screen.findByRole('searchbox'), { target: { value: 'unlisted' } });
    expect(await screen.findByText('没有匹配的成员')).toBeTruthy();
    expect(screen.getByText(/案头/)).toBeTruthy();
    expect(screen.getByRole('button', { name: '重新读取组织成员' })).toBeEnabled();
  });
});

describe('person panel', () => {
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

describe('reception in the root group member panel', () => {
  const uri = 'agent:owner:desk:' + WORKER_ID;
  const org = 'group-desk';
  const base = { conversationId: GROUP_ID };
  const lookup = { ...base, action: 'reception' };
  const off = { version: 'off', org: null, recipient: null };
  const active = { version: 'v2', org, recipient: uri };
  const answer = (reception: typeof off | typeof active) => ({ ok: true as const, items: [], reception });
  const enable = { ...base, action: 'setReception', receptionVersion: 'off', org, recipient: uri };
  const group = detail([BASE_MEMBERS[0], { ...BASE_MEMBERS[2], address: uri }]);
  const button = (name: string) => screen.getByRole('button', { name });
  const choose = '选择 Worker 接待';
  function display(admission: NonNullable<GroupAdminApi['admission']>, config: {
    detail?: GroupDetail; authority?: boolean; address?: string; other?: boolean; legacy?: boolean; offline?: boolean;
  } = {}) {
    const { source } = groupDirectory(() => true, config.authority ?? true, true);
    const local = { actor: WORKER_ID, agentId: WORKER_ID, uri: config.address ?? uri, owner: 'owner',
      host: 'desk', displayName: 'Worker', provider: null, model: null, harness: null, preferredHarness: null,
      capabilities: [], runState: { runtime: config.offline ? 'offline' as const : 'online' as const }, cwd: null, homeMtimeMs: null, createdAtMs: null,
      hasLastSessionId: true, lastActiveAtMs: 10 };
    const caps = { ...capabilities({ admission, getGroup: async () => config.detail ?? group }),
      agents: { list: async () => [local] } as AgentsApi };
    const [desk] = source.initial.orgs!;
    const data = config.other ? { ...source, initial: { ...source.initial,
      orgs: [desk, { ...desk, id: 'lab', name: '另一组织' }] } } : source;
    return (currentOrgId = org) => <OrgDomainProvider source={data}>
      <GroupHarness currentOrgId={currentOrgId} caps={caps} legacy={config.legacy} />
    </OrgDomainProvider>;
  }
  async function enter() {
    fireEvent.click(await screen.findByRole('button', { name: '设置群接待' }));
  }

  it('starts closed, confirms disclosure, writes once with the observed version and checks both changes', async () => {
    const send = vi.fn().mockResolvedValueOnce(answer(off)).mockResolvedValueOnce(answer(active))
      .mockResolvedValueOnce(answer(active)).mockResolvedValueOnce(answer({ ...off, version: 'v3' }))
      .mockResolvedValueOnce(answer({ ...off, version: 'v3' }));
    render(display(send)());
    await screen.findByRole('button', { name: '审批入群申请' });
    expect(send).not.toHaveBeenCalled();
    await enter();
    fireEvent.click(await screen.findByRole('button', { name: choose }));
    expect(screen.getByText(/群全名和创建者/)).toHaveTextContent('案头');
    fireEvent.click(button('取消'));
    expect(send.mock.calls).toEqual([[lookup]]);
    fireEvent.click(button(choose));
    const confirm = button('确认开启接待');
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    expect(await screen.findByRole('button', { name: '停止接待' })).toBeVisible();
    expect(send.mock.calls).toEqual([[lookup], [enable], [lookup]]);
    fireEvent.click(button('停止接待'));
    expect(send).toHaveBeenCalledTimes(3);
    fireEvent.click(button('确认停止接待'));
    await screen.findByText('未开启接待');
    expect(send.mock.calls.slice(3)).toEqual([[{ ...base, action: 'setReception', receptionVersion: 'v2' }], [lookup]]);
  });

  it.each(['unknown', 'changed'] as const)('requires readback on %s and never replays the write', async fault => {
    const send = vi.fn().mockResolvedValueOnce(answer(off));
    if (fault === 'unknown') send.mockRejectedValueOnce(new Error('private detail'));
    else send.mockResolvedValueOnce(answer(active));
    send.mockResolvedValueOnce(answer(fault === 'unknown' ? active : off)).mockResolvedValue(answer(off));
    render(display(send)());
    await enter();
    fireEvent.click(await screen.findByRole('button', { name: choose }));
    fireEvent.click(button('确认开启接待'));
    if (fault === 'unknown') {
      await screen.findByText(/尚未核实/);
      expect(screen.queryByText(/private detail/)).toBeNull();
      fireEvent.click(button('重新核对设置'));
      expect(await screen.findByRole('button', { name: '停止接待' })).toBeVisible();
    } else {
      await screen.findByText(/已变化/);
    }
    expect(send.mock.calls).toEqual([[lookup], [enable], [lookup]]);
  });

  it('discards the old selection and late read on organization changes', async () => {
    let settle!: (v: ReturnType<typeof answer>) => void;
    const send = vi.fn().mockResolvedValueOnce(answer(off))
      .mockImplementationOnce(() => new Promise(resolve => { settle = resolve; }));
    const view = display(send, { other: true });
    const panel = render(view());
    await enter();
    fireEvent.click(await screen.findByRole('button', { name: choose }));
    panel.rerender(view('lab'));
    expect(screen.queryByText('确认开启接待')).toBeNull();
    await enter();
    panel.rerender(view());
    await act(async () => settle(answer(active)));
    expect(screen.queryByText('停止接待')).toBeNull();
    expect(send.mock.calls).toEqual([[lookup], [lookup]]);
  });

  it('keeps review accessible on a connection that does not support reception', async () => {
    const send = vi.fn();
    render(display(send, { legacy: true })());
    await screen.findByRole('button', { name: '审批入群申请' });
    expect(screen.queryByRole('button', { name: '设置群接待' })).toBeNull();
    expect(send).not.toHaveBeenCalled();
  });

  it('checks the new address and version on reassignment before reporting the new choice', async () => {
    const from = { ...active, recipient: 'agent:owner:desk:' + RESEARCH_ID, version: 'v1' };
    const send = vi.fn().mockResolvedValueOnce(answer(from)).mockResolvedValue(answer(active));
    render(display(send)());
    await enter();
    fireEvent.click(await screen.findByRole('button', { name: choose }));
    expect(screen.getByText(/未执行授权将失效/)).toBeVisible();
    expect(send.mock.calls).toEqual([[lookup]]);
    fireEvent.click(button('确认更换接待'));
    await screen.findByText(/已指定/);
    expect(send.mock.calls).toEqual([[lookup], [{ ...enable, receptionVersion: 'v1' }], [lookup]]);
    expect(button('停止接待')).toBeVisible();
  });

  it.each([{ authority: false }, { offline: true }, { address: 'agent:owner:elsewhere:' + WORKER_ID }])(
    'prevents selection without matching local facts, while still allowing revocation (%o)', async config => {
      const send = vi.fn().mockResolvedValueOnce(answer(off)).mockResolvedValue(answer(active));
      render(display(send, config)());
      await enter();
      await screen.findByText('未开启接待');
      expect(screen.queryByRole('button', { name: choose })).toBeNull();
      fireEvent.click(button('重新核对设置'));
      expect(await screen.findByRole('button', { name: '停止接待' })).toBeVisible();
      expect(send.mock.calls).toEqual([[lookup], [lookup]]);
    });

  it.each([{ ...group, createdBy: 'user:someone' }, { ...group, canManageMembers: false },
    { ...group, members: [{ ...group.members[0], manager: false }, group.members[1]] }])(
    'offers no setting unless the current manager is the creator', async detail => {
      const send = vi.fn();
      render(display(send, { detail })());
      await screen.findByText('2 位成员');
      expect(screen.queryByRole('button', { name: '设置群接待' })).toBeNull();
      expect(send).not.toHaveBeenCalled();
    });
});
