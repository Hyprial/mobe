/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.2, §1.12, §1.15, §5.1, layer E):
 * - Pins pure view models and validation (`validateGroupTitle` 200 vs 201, `validateGroupCreate` empty title and
 *   no members) plus controller behavior for `chat-new` (target picker only, no composer/chips) and `group-new`
 *   (validation toasts, create navigation, rejection toast preserving form, unknown retry reusing idempotencyKey).
 * - jsdom evidence with hand-written ports only.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import { DomainError, TransportError } from '../../../src/client';
import {
  ChatNewView,
  GroupNewView,
  chatNewViewModel,
  groupNewViewModel,
  useChatNewController,
  useGroupNewController,
  validateGroupCreate,
  validateGroupTitle,
} from '../../../src/features/chat';
import type { GroupAdminApi, GroupDetail, MessageReadApi } from '../../../src/features/chat-channels';
import type { GuiRoute } from '../../../src/state/routes';

const OWNER = 'user:owner';
const WORKER_URI = 'agent:owner:node:worker';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const RESEARCH_URI = 'agent:owner:node:research';
const RESEARCH_ID = 'a.researchaaaaaaaaaaaaaaaaaa';
const CREATED_GROUP_ID = 'g.newgroupaaaaaaaaaaaaaaaaaa';

const DIAGNOSTICS = {
  method: 'conversations.create',
  requestId: 'req-1',
  status: null,
  dispatch: 'unknown' as const,
  catalogDigest: null,
  attempts: 1,
  startedAt: 1,
  durationMs: 5,
};

function makeReadApi(): MessageReadApi {
  return {
    query: async () => [],
    conversations: async () => ({ entries: [], groups: [], nextCursor: null, recordAvailable: true }),
    history: async () => ({ entries: [], nextCursor: null, recordAvailable: true }),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
}

function makeGroupDetail(title: string, members: readonly string[]): GroupDetail {
  return {
    conversationId: CREATED_GROUP_ID,
    title,
    createdBy: OWNER,
    createdAtMs: 10_000,
    members: [
      { memberId: OWNER, kind: 'user', displayName: 'Owner', manager: true, joinedAtMs: 10_000, addedBy: OWNER },
      ...members.map((memberId) => ({
        memberId,
        kind: 'agent' as const,
        displayName: memberId === WORKER_ID ? 'Worker' : 'Research',
        manager: false,
        joinedAtMs: 10_000,
        addedBy: OWNER,
      })),
    ],
    self: OWNER,
    canManageMembers: true,
  };
}

function fakeChatSend(): GuiCapabilities['chatSend'] {
  return {
    send: async () => ({ status: 'not-started', notice: '' }),
    recover: async () => ({ status: 'idle' }),
    pendingOperationKey: () => null,
    abandon: () => undefined,
    clear: () => undefined,
  } as unknown as GuiCapabilities['chatSend'];
}

function ChatNewHarness({
  capabilities,
  navigate,
}: {
  readonly capabilities: GuiCapabilities;
  readonly navigate: (route: GuiRoute) => void;
}) {
  const view = useChatNewController({ capabilities, navigate });
  return <ChatNewView {...view} />;
}

function GroupNewHarness({
  capabilities,
  navigate,
  toast,
  people,
  currentOrgId,
}: {
  readonly currentOrgId?: string;
  readonly capabilities: GuiCapabilities;
  readonly navigate: (route: GuiRoute) => void;
  readonly toast: Parameters<typeof useGroupNewController>[0]['notify'];
  readonly people?: Parameters<typeof useGroupNewController>[0]['people'];
}) {
  const view = useGroupNewController({ capabilities, navigate, notify: toast, people, currentOrgId });
  return <GroupNewView {...view} />;
}

describe('new-view-model validation and projections', () => {
  it('accepts a 200-char group title and rejects empty or 201-char titles', () => {
    expect(validateGroupTitle('   ')).toEqual({
      ok: false,
      error: { kind: 'empty-title', toast: '先给群聊起个名字' },
    });
    const maxTitle = '群'.repeat(200);
    expect(validateGroupTitle(` ${maxTitle} `)).toEqual({ ok: true, title: maxTitle });
    expect(validateGroupTitle('群'.repeat(201))).toEqual({
      ok: false,
      error: { kind: 'title-too-long', toast: '群聊名称最多 200 个字符' },
    });
  });

  it('requires at least one member after validating the group title', () => {
    expect(validateGroupCreate('', [])).toEqual({
      ok: false,
      error: { kind: 'empty-title', toast: '先给群聊起个名字' },
    });
    expect(validateGroupCreate('架构讨论', [])).toEqual({
      ok: false,
      error: { kind: 'no-members', toast: '至少选择一位成员' },
    });
    expect(validateGroupCreate(' 架构讨论 ', [WORKER_ID])).toEqual({
      ok: true,
      title: '架构讨论',
      members: [WORKER_ID],
    });
  });

  it('formats agent candidates as 名 · Agent and person candidates as 名, and disables create with no candidates', () => {
    const emptyModel = groupNewViewModel({
      available: true,
      candidateStatus: 'ready',
      candidates: [],
      name: '空群',
      selectedIds: [],
      createState: { status: 'idle' },
    });
    expect(emptyModel.canCreate).toBe(false);

    const readyModel = groupNewViewModel({
      available: true,
      candidateStatus: 'ready',
      candidates: [
        { id: WORKER_ID, name: 'Worker', kind: 'agent' },
        { id: 'user:zhou', name: '小周', kind: 'user' },
      ],
      name: '',
      selectedIds: [WORKER_ID],
      createState: { status: 'idle' },
    });
    expect(readyModel.canCreate).toBe(true);
    expect(readyModel.candidates.map((c) => [c.label, c.checked])).toEqual([
      ['Worker · Agent', true],
      ['小周', false],
    ]);
    expect(readyModel.selectedItems.map((item) => item.name)).toEqual(['Worker']);

    const filteredModel = groupNewViewModel({
      available: true,
      candidateStatus: 'ready',
      candidates: [
        { id: WORKER_ID, name: 'Worker', kind: 'agent', ownerLabel: 'Alice', deviceLabel: 'mac-mini' },
        { id: 'user:zhou', name: '小周', kind: 'user' },
      ],
      name: '讨论群',
      searchQuery: '小周',
      selectedIds: [WORKER_ID],
      createState: { status: 'idle' },
    });
    expect(filteredModel.visibleCandidates.map((c) => c.id)).toEqual(['user:zhou']);
    expect(filteredModel.selectedItems.map((item) => item.id)).toEqual([WORKER_ID]);
    expect(filteredModel.candidates[0]?.attribution).toBe('Alice 的 Agent · 设备 mac-mini');
  });

  it('projects chat-new states cleanly', () => {
    expect(chatNewViewModel(null).status).toBe('unavailable');
    expect(chatNewViewModel({ status: 'loading', targets: [] }).status).toBe('loading');
    expect(chatNewViewModel({ status: 'error', error: '失败', targets: [] })).toMatchObject({ status: 'error', error: '失败' });
    expect(chatNewViewModel({ status: 'ready', targets: [] }).status).toBe('empty');
  });
});

describe('chat-new controller and view', () => {
  it('reloads only eligible targets on returning to the picker without recreating the session', async () => {
    let created = false;
    const read = makeReadApi();
    const conversations = vi.spyOn(read, 'conversations');
    const query = vi.spyOn(read, 'query');
    const navigate = vi.fn();
    const targets = vi.fn(async () => created ? [
      { targetKind: 'agent' as const, targetUri: RESEARCH_URI, actor: RESEARCH_URI, deliverable: true, displayName: 'New member' },
      { targetKind: 'agent' as const, targetUri: WORKER_URI, actor: WORKER_URI, deliverable: false, displayName: 'Worker' },
      { targetKind: 'agent' as const, targetUri: 'invalid', actor: 'invalid', deliverable: true, displayName: 'Malformed' },
    ] : [{ targetKind: 'agent' as const, targetUri: WORKER_URI, actor: WORKER_URI, deliverable: true, displayName: 'Worker' }]);
    const capabilities: GuiCapabilities = {
      ...createWebGuiCapabilities(), messageRead: read, chatTargets: targets, chatSend: fakeChatSend(),
      chatSession: { actor: OWNER, generation: 'picker' },
    };
    const first = render(<ChatNewHarness capabilities={capabilities} navigate={navigate} />);
    await screen.findByRole('button', { name: /Worker/ });
    first.unmount();
    created = true;
    render(<ChatNewHarness capabilities={capabilities} navigate={navigate} />);
    const target = await screen.findByRole('button', { name: /New member/ });
    expect(screen.queryByRole('button', { name: /Worker|Malformed/ })).toBeNull();
    expect(targets.mock.calls).toEqual([['agent'], ['user'], ['agent'], ['user']]);
    expect(query).toHaveBeenCalledTimes(2);
    expect(conversations).toHaveBeenCalledTimes(1);
    expect(navigate).not.toHaveBeenCalled();
    fireEvent.click(target);
    expect(navigate).toHaveBeenCalledWith({ page: 'chat', targetUri: RESEARCH_URI });
  });

  it('blocks stale picks on a refresh error and retries only the target read', async () => {
    const read = makeReadApi();
    const conversations = vi.spyOn(read, 'conversations');
    const targets = vi.fn(async () => [
      { targetKind: 'agent' as const, targetUri: WORKER_URI, actor: WORKER_URI, deliverable: true, displayName: 'Worker' },
    ]);
    const capabilities: GuiCapabilities = {
      ...createWebGuiCapabilities(), messageRead: read, chatTargets: targets, chatSend: fakeChatSend(),
      chatSession: { actor: OWNER, generation: 'error' },
    };
    const first = render(<ChatNewHarness capabilities={capabilities} navigate={vi.fn()} />);
    await screen.findByRole('button', { name: /Worker/ });
    first.unmount();
    targets.mockRejectedValueOnce(new Error('目录已失效'));
    render(<ChatNewHarness capabilities={capabilities} navigate={vi.fn()} />);
    expect(await screen.findByText(/目录已失效/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Worker/ })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /重试/ }));
    await screen.findByRole('button', { name: /Worker/ });
    expect(targets.mock.calls).toEqual([['agent'], ['user'], ['agent'], ['user'], ['agent'], ['user']]);
    expect(conversations).toHaveBeenCalledTimes(1);
  });

  it('lists deliverable targets without a composer or chips and navigates to targetUri on pick', async () => {
    const navigate = vi.fn();
    const capabilities: GuiCapabilities = {
      ...createWebGuiCapabilities(),
      messageRead: makeReadApi(),
      chatSend: fakeChatSend(),
      chatTargets: async () => [
        { targetKind: 'agent', targetUri: WORKER_URI, actor: WORKER_URI, deliverable: true, agentId: WORKER_ID, displayName: 'Worker' },
        { targetKind: 'agent', targetUri: 'agent:owner:node:offline', actor: 'agent:owner:node:offline', deliverable: false, displayName: 'Offline' },
      ],
      chatSession: { actor: OWNER, generation: 'one' },
    };
    const { container } = render(<ChatNewHarness capabilities={capabilities} navigate={navigate} />);

    expect(container.querySelector('[data-page="chat-new"]')).not.toBeNull();
    const button = await screen.findByRole('button', { name: /Worker/ });
    expect(screen.queryByRole('button', { name: /Offline/ })).toBeNull();
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(screen.queryByText('帮我整理今天的待办')).toBeNull();

    fireEvent.click(button);
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledWith({ page: 'chat', targetUri: WORKER_URI });
  });

  it('shows empty state when no target is deliverable and retries after a read failure', async () => {
    let fail = true;
    const targets = vi.fn(async () => {
      if (fail) throw new Error('目标目录故障');
      return [];
    });
    const capabilities: GuiCapabilities = {
      ...createWebGuiCapabilities(),
      chatSend: fakeChatSend(),
      chatTargets: targets,
    };
    render(<ChatNewHarness capabilities={capabilities} navigate={vi.fn()} />);

    expect(await screen.findByText('目标目录故障')).toBeInTheDocument();
    fail = false;
    fireEvent.click(screen.getByRole('button', { name: /重试/ }));
    expect(await screen.findByText('没有可对话的对象')).toBeInTheDocument();
    expect(targets).toHaveBeenCalledTimes(2);
  });
});

describe('group-new controller and view', () => {
  function groupCapabilities(createGroup: GroupAdminApi['createGroup'], withTargets = true): GuiCapabilities {
    return {
      ...createWebGuiCapabilities(),
      messageRead: makeReadApi(),
      chatTargets: async () => (withTargets
        ? [
          { targetKind: 'agent', targetUri: WORKER_URI, actor: WORKER_URI, deliverable: true, agentId: WORKER_ID, displayName: 'Worker' },
          { targetKind: 'agent', targetUri: RESEARCH_URI, actor: RESEARCH_URI, deliverable: true, agentId: RESEARCH_ID, displayName: 'Research' },
        ]
        : []),
      groupAdmin: {
        createGroup,
        getGroup: async () => { throw new Error('unused'); },
        addMember: async () => { throw new Error('unused'); },
        removeMember: async () => { throw new Error('unused'); },
      },
      chatSession: { actor: OWNER, generation: 'one' },
    };
  }

  it('emits validation toasts for missing name and missing members without dispatching', async () => {
    const createGroup = vi.fn(async (params) => makeGroupDetail(params.title, params.members));
    const toast = vi.fn();
    const navigate = vi.fn();
    render(<GroupNewHarness capabilities={groupCapabilities(createGroup)} navigate={navigate} toast={toast} />);

    await screen.findByRole('switch', { name: 'Worker · Agent' });
    const submit = screen.getByRole('button', { name: '创建群聊' });
    fireEvent.click(submit);
    expect(toast).toHaveBeenLastCalledWith({ tone: 'warning', text: '先给群聊起个名字' });
    expect(createGroup).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '网络架构讨论' } });
    fireEvent.click(submit);
    expect(toast).toHaveBeenLastCalledWith({ tone: 'warning', text: '至少选择一位成员' });
    expect(createGroup).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  it('uses one aligned member label for the searchable member field', async () => {
    const createGroup = vi.fn(async (params) => makeGroupDetail(params.title, params.members));
    render(<GroupNewHarness capabilities={groupCapabilities(createGroup)} navigate={vi.fn()} toast={vi.fn()} />);

    await screen.findByRole('switch', { name: 'Worker · Agent' });
    expect(screen.getByLabelText('成员')).toBeInTheDocument();
    expect(screen.queryByText('搜索成员')).toBeNull();
  });

  it.each([undefined, 'group-origin'])('creates a group and opens it with its original organisation %s', async currentOrgId => {
    const createGroup = vi.fn(async (params) => makeGroupDetail(params.title, params.members));
    const toast = vi.fn();
    const navigate = vi.fn();
    render(<GroupNewHarness currentOrgId={currentOrgId} capabilities={groupCapabilities(createGroup)} navigate={navigate} toast={toast} />);

    const workerSwitch = await screen.findByRole('switch', { name: 'Worker · Agent' });
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: ' 网络架构讨论 ' } });
    fireEvent.click(workerSwitch);
    expect(workerSwitch).toHaveAttribute('aria-checked', 'true');

    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
    await waitFor(() => expect(navigate).toHaveBeenCalledWith({
      page: 'chat', conversationId: CREATED_GROUP_ID, ...(currentOrgId ? { orgId: currentOrgId } : {}),
    }));
    expect(createGroup).toHaveBeenCalledWith(expect.objectContaining({
      title: '网络架构讨论',
      members: [WORKER_ID],
    }));
    expect(toast).not.toHaveBeenCalled();
  });

  it('toasts and keeps the form intact when creation is definitively rejected', async () => {
    const createGroup = vi.fn(async () => {
      throw new DomainError('INVALID_ARGUMENT', 'bad title', null, { ...DIAGNOSTICS, dispatch: 'dispatched' });
    });
    const toast = vi.fn();
    const navigate = vi.fn();
    render(<GroupNewHarness capabilities={groupCapabilities(createGroup)} navigate={navigate} toast={toast} />);

    const workerSwitch = await screen.findByRole('switch', { name: 'Worker · Agent' });
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '评审群' } });
    fireEvent.click(workerSwitch);
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));

    await waitFor(() => expect(toast).toHaveBeenCalledWith({ tone: 'error', text: '创建群聊暂不可用。' }));
    expect(screen.getByLabelText('群聊名称')).toHaveValue('评审群');
    expect(workerSwitch).toHaveAttribute('aria-checked', 'true');
    expect(navigate).not.toHaveBeenCalled();
  });

  it('shows in-place unknown notice and retries with the exact same idempotencyKey', async () => {
    const keys: string[] = [];
    let attempt = 0;
    const createGroup = vi.fn(async (params: { readonly title: string; readonly members: readonly string[]; readonly idempotencyKey: string }) => {
      keys.push(params.idempotencyKey);
      attempt += 1;
      if (attempt === 1) {
        throw new TransportError('network', 'DAEMON_UNAVAILABLE', 'connection dropped', DIAGNOSTICS);
      }
      return makeGroupDetail(params.title, params.members);
    });
    const toast = vi.fn();
    const navigate = vi.fn();
    render(<GroupNewHarness capabilities={groupCapabilities(createGroup)} navigate={navigate} toast={toast} />);

    const workerSwitch = await screen.findByRole('switch', { name: 'Worker · Agent' });
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '重试群' } });
    fireEvent.click(workerSwitch);
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));

    expect(await screen.findByText(/建群结果未知/)).toBeInTheDocument();
    expect(toast).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '创建群聊' })).toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: '重试建群' }));
    expect(keys).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: '确认重试' }));
    await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: CREATED_GROUP_ID }));
    expect(keys).toHaveLength(2);
    expect(keys[0]).toBe(keys[1]);
  });

  it('allows dismissal after remount and starts a different intent with a fresh key', async () => {
    const createGroup = vi.fn<GroupAdminApi['createGroup']>();
    createGroup.mockRejectedValueOnce(new TransportError('network', 'DAEMON_UNAVAILABLE', 'connection dropped', DIAGNOSTICS));
    createGroup.mockImplementation(async (params) => makeGroupDetail(params.title, params.members));
    const capabilities = groupCapabilities(createGroup);
    const navigate = vi.fn();
    const props = { capabilities, navigate, toast: vi.fn() };
    const form = render(<GroupNewHarness {...props} />);
    fireEvent.click(await screen.findByRole('switch', { name: 'Worker · Agent' }));
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '原群名' } });
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
    await screen.findByText(/建群结果未知/);
    form.unmount();

    render(<GroupNewHarness {...props} />);
    fireEvent.click(await screen.findByRole('button', { name: '放弃' }));
    const name = screen.getByLabelText('群聊名称');
    expect(name).toBeEnabled();
    expect(name).toHaveValue('原群名');
    fireEvent.change(name, { target: { value: '另一个群' } });
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
    await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: CREATED_GROUP_ID }));
    expect(createGroup.mock.calls.map(([params]) => params.title)).toEqual(['原群名', '另一个群']);
    expect(createGroup.mock.calls[0]?.[0].idempotencyKey).not.toBe(createGroup.mock.calls[1]?.[0].idempotencyKey);
  });

  it('does not navigate after a create receipt arrives on an unmounted form', async () => {
    let complete!: (detail: GroupDetail) => void;
    const createGroup = vi.fn(() => new Promise<GroupDetail>(resolve => { complete = resolve; }));
    const navigate = vi.fn();
    const form = render(<GroupNewHarness capabilities={groupCapabilities(createGroup)} navigate={navigate} toast={vi.fn()} />);
    fireEvent.click(await screen.findByRole('switch', { name: 'Worker · Agent' }));
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '新群' } });
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
    expect(createGroup).toHaveBeenCalledOnce();
    form.unmount();
    await act(async () => { complete(makeGroupDetail('新群', [WORKER_ID])); });
    expect(navigate).not.toHaveBeenCalled();
  });

  it('does not turn directory entries into eligible people without a verified organization', async () => {
    const createGroup = vi.fn(async (params) => makeGroupDetail(params.title, params.members));
    const person = { createdAtMs: 0, updatedAtMs: 0, userKey: 'fixture-person', displayName: '小周',
      nickname: null, realName: null, owner: 'zhou', kind: 'member' as const };
    const people = vi.fn(async () => [person, { ...person, owner: 'owner', displayName: '我' },
      { ...person, owner: null, displayName: '访客', kind: 'guest' as const }]);
    render(<GroupNewHarness capabilities={groupCapabilities(createGroup, false)} navigate={vi.fn()} toast={vi.fn()} people={people} />);
    expect(await screen.findByText('还没有可加入的成员')).toBeInTheDocument();
    expect(screen.queryByRole('switch', { name: '小周' })).toBeNull();
    expect(screen.queryByRole('switch', { name: '我' })).toBeNull();
    expect(screen.queryByRole('switch', { name: '访客' })).toBeNull();
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '两人评审' } });
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
    expect(createGroup).not.toHaveBeenCalled();
  });

  it('shows the empty candidate state and disables 创建群聊 when no candidates exist', async () => {
    const createGroup = vi.fn(async (params) => makeGroupDetail(params.title, params.members));
    render(<GroupNewHarness capabilities={groupCapabilities(createGroup, false)} navigate={vi.fn()} toast={vi.fn()} />);

    expect(await screen.findByText('还没有可加入的成员')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '创建群聊' })).toBeDisabled();
  });
});
