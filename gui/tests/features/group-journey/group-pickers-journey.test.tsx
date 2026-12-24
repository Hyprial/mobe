/**
 * Decision record (DEV-UI-04 group pickers, 2026-12-12):
 * - Behavior tests covering #522 F12, B07, B08, B09 and #455 J01, J03 across GroupNewView and GroupPanel:
 *   search filtering with surviving selected summary/count, explicit confirm/cancel, organization setup
 *   round-trip with scoped session draft and candidate revalidation, subject isolation, no replay on unknown,
 *   factual owner/device/addedBy attribution, ordinary member application vs manager review,
 *   cross-owner refusal while preserving same-owner flows, and missing title/avatar edit notifications.
 * - jsdom evidence with hand-written ports and real NotificationsProvider/ToastHost only.
 */
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import { DomainError, TransportError } from '../../../src/client';
import type { AgentsApi } from '../../../src/features/agents';
import {
  GroupNewView,
  GroupPanel,
  useGroupNewController,
  useGroupPanel,
  type ConversationPorts,
} from '../../../src/features/chat';
import type { GroupAdminApi, GroupDetail, GroupMember, MessageReadApi } from '../../../src/features/chat-channels';
import { OrgDomainProvider, UNWIRED_SNAPSHOT, createUnwiredGateway, type OrgDomainSource } from '../../../src/features/org';
import type { GuiRoute, ObjectPanelSubject } from '../../../src/state/routes';
import { newOrgDetail } from '../../support/org-fixture-data';
import { expectUnavailableToast, renderWithNotifications } from '../../support/notify-harness';

const ALICE = 'user:alice';
const ZHOU = 'user:zhou';
const GROUP_ID = 'g.journeygroupaaaaaaaaaaaaaa';
const RESEARCH_ID = 'a.researchaaaaaaaaaaaaaaaaaa';
const ASSISTANT_ID = 'a.assistantaaaaaaaaaaaaaaaaa';
const REMOVED_ID = 'a.removedaaaaaaaaaaaaaaaaaaa';
const RESEARCH_URI = 'agent:alice:mac-mini:research';
const ASSISTANT_URI = 'agent:alice:mac-mini:assistant';
const REMOVED_URI = 'agent:alice:mac-mini:removed';

const DIAGNOSTICS = {
  method: 'conversations.create',
  requestId: 'req-journey-1',
  status: 400,
  dispatch: 'dispatched' as const,
  catalogDigest: 'd1',
  attempts: 1,
  startedAt: 1,
  durationMs: 4,
};

afterEach(() => {
  window.history.replaceState(null, '');
});

function makeAgentRow(uri: string, actor: string, displayName: string, agentId: string, owner = 'alice', host = 'mac-mini') {
  return {
    actor,
    agentId,
    uri,
    displayName,
    owner,
    host,
    provider: null,
    model: null,
    harness: null,
    preferredHarness: null,
    capabilities: [],
    runState: { runtime: 'online' as const },
    cwd: null,
    homeMtimeMs: null,
    createdAtMs: null,
    hasLastSessionId: null,
    lastActiveAtMs: null,
  };
}

function makeReadApi(): MessageReadApi {
  return {
    query: async () => [],
    conversations: async () => ({ entries: [], groups: [], nextCursor: null, recordAvailable: true }),
    history: async () => ({ entries: [], nextCursor: null, recordAvailable: true }),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
}

function makeMember(
  memberId: string,
  kind: 'user' | 'agent',
  displayName: string,
  options: { manager?: boolean; addedBy?: string; address?: string } = {},
): GroupMember {
  return {
    memberId,
    kind,
    displayName,
    manager: options.manager ?? false,
    joinedAtMs: 10_000,
    addedBy: options.addedBy ?? ALICE,
    ...(options.address ? { address: options.address } : {}),
  };
}

function makeGroupDetail(overrides: Partial<GroupDetail> = {}): GroupDetail {
  return {
    conversationId: GROUP_ID,
    title: '周末协作',
    createdBy: ALICE,
    createdAtMs: 10_000,
    self: ALICE,
    canManageMembers: true,
    members: [
      makeMember(ALICE, 'user', 'Alice', { manager: true, addedBy: ALICE }),
      makeMember(ZHOU, 'user', '小周', { addedBy: ALICE }),
      makeMember(RESEARCH_ID, 'agent', 'Research', { addedBy: ALICE, address: RESEARCH_URI }),
    ],
    ...overrides,
  };
}

const STATIC_PEOPLE = async () => [
  { createdAtMs: 0, updatedAtMs: 0, userKey: 'u-alice', displayName: 'Alice', nickname: null, realName: null, owner: 'alice', kind: 'member' as const },
  { createdAtMs: 0, updatedAtMs: 0, userKey: 'u-zhou', displayName: '小周', nickname: null, realName: null, owner: 'zhou', kind: 'member' as const },
];

function makeOrgSource(orgs: readonly { id: string; name: string }[]): OrgDomainSource {
  return {
    initial: {
      ...UNWIRED_SNAPSHOT,
      status: 'ready',
      orgs: orgs.map((o) => ({
        id: o.id,
        name: o.name,
        kind: 'work' as const,
        role: 'owner' as const,
        lifecycle: 'active' as const,
        ownerLabel: 'Alice',
        authorityDevice: true,
        deviceCount: 1,
        parentId: null,
        tailnetId: null,
      })),
    },
    createGateway: () => createUnwiredGateway(),
  };
}

function makeNewCapabilities(options: {
  actor?: string;
  generation?: string;
  includeRemoved?: boolean;
  createGroup?: GroupAdminApi['createGroup'];
  admission?: GroupAdminApi['admission'];
  addMember?: GroupAdminApi['addMember'];
} = {}): GuiCapabilities {
  const actor = options.actor ?? ALICE;
  const generation = options.generation ?? 'gen-1';
  const rows = [
    makeAgentRow(RESEARCH_URI, 'research', 'Research', RESEARCH_ID, 'alice', 'mac-mini'),
    makeAgentRow(ASSISTANT_URI, 'assistant', '周末小帮手', ASSISTANT_ID, 'alice', 'mac-mini'),
    ...(options.includeRemoved ? [makeAgentRow(REMOVED_URI, 'removed', '待删助手', REMOVED_ID, 'alice', 'mac-mini')] : []),
  ];
  const targets = [
    { targetKind: 'agent', targetUri: RESEARCH_URI, actor: RESEARCH_URI, deliverable: true, agentId: RESEARCH_ID, displayName: 'Research' },
    { targetKind: 'agent', targetUri: ASSISTANT_URI, actor: ASSISTANT_URI, deliverable: true, agentId: ASSISTANT_ID, displayName: '周末小帮手' },
    ...(options.includeRemoved
      ? [{ targetKind: 'agent', targetUri: REMOVED_URI, actor: REMOVED_URI, deliverable: true, agentId: REMOVED_ID, displayName: '待删助手' }]
      : []),
  ];
  return {
    ...createWebGuiCapabilities(),
    agents: { list: async () => rows } as AgentsApi,
    messageRead: makeReadApi(),
    chatTargets: async () => targets,
    groupAdmin: {
      createGroup: options.createGroup ?? (async ({ title, members }) => makeGroupDetail({
        title,
        members: [
          makeMember(ALICE, 'user', 'Alice', { manager: true, addedBy: ALICE }),
          ...members.map((id) => makeMember(id, id.startsWith('user:') ? 'user' : 'agent', id === ASSISTANT_ID ? '周末小帮手' : id === RESEARCH_ID ? 'Research' : '小周')),
        ],
      })),
      getGroup: async () => makeGroupDetail(),
      admission: options.admission,
      addMember: options.addMember ?? (async () => ({ conversationId: GROUP_ID, members: [], entryId: null })),
      removeMember: async () => ({ conversationId: GROUP_ID, members: [], entryId: null }),
    },
    chatSession: { actor, generation },
  };
}

function GroupNewHarness({
  capabilities,
  navigate = vi.fn(),
  toast = vi.fn(),
  backToChat,
  people = STATIC_PEOPLE,
  onCreateOrg,
}: {
  readonly capabilities: GuiCapabilities;
  readonly navigate?: (route: GuiRoute) => void;
  readonly toast?: Parameters<typeof useGroupNewController>[0]['notify'];
  readonly backToChat?: () => void;
  readonly people?: Parameters<typeof useGroupNewController>[0]['people'];
  readonly onCreateOrg?: () => void;
}) {
  const view = useGroupNewController({ capabilities, navigate, notify: toast, backToChat, people, onCreateOrg });
  return <GroupNewView {...view} />;
}

function GroupPanelHarness({
  capabilities,
  ports,
  canCall = () => true,
  canChangeAvatar = false,
  navigate = vi.fn(),
  openPanel = vi.fn(),
  toast = vi.fn(),
}: {
  readonly capabilities: GuiCapabilities;
  readonly ports?: Partial<ConversationPorts>;
  readonly canCall?: (method: string) => boolean;
  readonly canChangeAvatar?: boolean;
  readonly navigate?: (route: GuiRoute) => void;
  readonly openPanel?: (subject: ObjectPanelSubject | null) => void;
  readonly toast?: Parameters<typeof useGroupPanel>[0]['notify'];
}) {
  const view = useGroupPanel({
    conversationId: GROUP_ID,
    capabilities,
    ports: ports as ConversationPorts | undefined,
    canCall,
    canChangeAvatar,
    navigate,
    openPanel,
    notify: toast,
  });
  return <GroupPanel {...view} />;
}

describe('DEV-UI-04 new group picker journey (#522 F12, B07, B09; #455 J01)', () => {
  it('supports search with surviving selected names/count, factual owner/device attribution, and explicit confirm', async () => {
    const createGroup = vi.fn<GroupAdminApi['createGroup']>(async ({ title, members }) => makeGroupDetail({ title, members: members.map((id) => makeMember(id, id.startsWith('user:') ? 'user' : 'agent', id)) }));
    const navigate = vi.fn();
    renderWithNotifications(<GroupNewHarness capabilities={makeNewCapabilities({ createGroup })} navigate={navigate} />);

    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    const selectedRegion = screen.getByLabelText('已选成员');
    expect(within(selectedRegion).getByText('已选 0 位')).toBeInTheDocument();
    expect(screen.getAllByText(/Alice 的 Agent · 设备 mac-mini/).length).toBeGreaterThanOrEqual(2);

    const search = screen.getByRole('searchbox', { name: '成员' });
    expect(search.closest('.ui-field')).not.toBeNull();
    fireEvent.change(search, { target: { value: '小周' } });
    expect(screen.queryByRole('switch', { name: 'Research · Agent' })).toBeNull();
    fireEvent.click(screen.getByRole('switch', { name: '小周' }));
    expect(within(selectedRegion).getByText('已选 1 位')).toBeInTheDocument();
    expect(within(selectedRegion).getByText('小周')).toBeInTheDocument();

    fireEvent.change(search, { target: { value: '周末小帮手' } });
    expect(screen.queryByRole('switch', { name: '小周' })).toBeNull();
    expect(within(selectedRegion).getByText('已选 1 位')).toBeInTheDocument();
    expect(within(selectedRegion).getByText('小周')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('switch', { name: '周末小帮手 · Agent' }));
    expect(within(selectedRegion).getByText('已选 2 位')).toBeInTheDocument();
    expect(within(selectedRegion).getByText('周末小帮手')).toBeInTheDocument();

    fireEvent.change(search, { target: { value: '不存在的关键词' } });
    expect(screen.getByText('没有匹配的成员')).toBeInTheDocument();
    expect(within(selectedRegion).getByText('已选 2 位')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '清空搜索' }));
    expect(screen.getByRole('switch', { name: '小周' })).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByRole('switch', { name: '周末小帮手 · Agent' })).toHaveAttribute('aria-checked', 'true');

    expect(createGroup).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '周末协作' } });
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));

    await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: GROUP_ID }));
    expect(createGroup).toHaveBeenCalledWith(expect.objectContaining({
      title: '周末协作',
      members: [ZHOU, ASSISTANT_ID],
    }));
  });

  it('persists owner-scoped draft in merged history.state without URL rewrite or web storage, revalidates candidates, and clears on cancel or success', async () => {
    const navigate = vi.fn();
    const backToChat = vi.fn();
    const createGroup = vi.fn<GroupAdminApi['createGroup']>(async ({ title }) => makeGroupDetail({ title }));
    const initialUrl = window.location.href;
    const onCreateOrg = vi.fn();
    window.history.replaceState({ existingRouteKey: 'keep-me' }, '');

    const first = renderWithNotifications(
      <OrgDomainProvider source={makeOrgSource([])}>
        <GroupNewHarness
          capabilities={makeNewCapabilities({ actor: ALICE, generation: 'g-b07', includeRemoved: true, createGroup })}
          navigate={navigate}
          onCreateOrg={onCreateOrg}
          backToChat={backToChat}
        />
      </OrgDomainProvider>,
    );

    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '组织前草稿' } });
    fireEvent.click(screen.getByRole('switch', { name: '周末小帮手 · Agent' }));
    fireEvent.click(screen.getByRole('switch', { name: '待删助手 · Agent' }));
    fireEvent.click(screen.getByRole('button', { name: '先创建组织' }));
    expect(onCreateOrg).toHaveBeenCalledOnce();
    expect(navigate).not.toHaveBeenCalled();
    expect(window.location.href).toBe(initialUrl);
    expect((window.history.state as Record<string, unknown>)?.existingRouteKey).toBe('keep-me');
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
    first.unmount();

    const otherSubject = renderWithNotifications(
      <GroupNewHarness
        capabilities={makeNewCapabilities({ actor: ZHOU, generation: 'g-b07', createGroup })}
        navigate={navigate}
      />,
    );
    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    expect(screen.getByLabelText('群聊名称')).toHaveValue('');
    expect(within(screen.getByLabelText('已选成员')).getByText('已选 0 位')).toBeInTheDocument();
    otherSubject.unmount();

    const changed = vi.fn();
    const restored = renderWithNotifications(
      <OrgDomainProvider source={makeOrgSource([{ id: 'org-acme', name: 'Acme' }])}>
        <GroupNewHarness
          capabilities={makeNewCapabilities({ actor: ALICE, generation: 'g-b07', includeRemoved: false, createGroup })}
          toast={changed}
          navigate={navigate}
          backToChat={backToChat}
        />
      </OrgDomainProvider>,
    );
    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    expect(screen.getByLabelText('群聊名称')).toHaveValue('组织前草稿');
    await waitFor(() => expect(within(screen.getByLabelText('已选成员')).getByText('已选 1 位')).toBeInTheDocument());
    expect(screen.getByRole('switch', { name: '周末小帮手 · Agent' })).toHaveAttribute('aria-checked', 'true');
    expect(within(screen.getByLabelText('已选成员')).queryByText('待删助手')).toBeNull();
    expect(changed).toHaveBeenCalledWith({ tone: 'warning', text: '草稿中有 1 位成员已无法加入，请重新核对已选成员。' });
    expect(createGroup).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    expect(backToChat).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText('群聊名称')).toHaveValue('');
    expect(within(screen.getByLabelText('已选成员')).getByText('已选 0 位')).toBeInTheDocument();
    expect((window.history.state as Record<string, unknown>)?.existingRouteKey).toBe('keep-me');
    restored.unmount();

    const afterCancel = renderWithNotifications(
      <GroupNewHarness
        capabilities={makeNewCapabilities({ actor: ALICE, generation: 'g-b07', createGroup })}
        navigate={navigate}
      />,
    );
    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    expect(screen.getByLabelText('群聊名称')).toHaveValue('');
    expect(within(screen.getByLabelText('已选成员')).getByText('已选 0 位')).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '成功清草稿' } });
    fireEvent.click(screen.getByRole('switch', { name: '周末小帮手 · Agent' }));
    fireEvent.click(screen.getByRole('button', { name: '前往组织设置' }));
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
    await waitFor(() => expect(createGroup).toHaveBeenCalledTimes(1));
    afterCancel.unmount();

    renderWithNotifications(
      <GroupNewHarness
        capabilities={makeNewCapabilities({ actor: ALICE, generation: 'g-b07', createGroup })}
        navigate={navigate}
      />,
    );
    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    expect(screen.getByLabelText('群聊名称')).toHaveValue('');
    expect(within(screen.getByLabelText('已选成员')).getByText('已选 0 位')).toBeInTheDocument();
    expect((window.history.state as Record<string, unknown>)?.existingRouteKey).toBe('keep-me');
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it('preserves unsubmitted draft across browser refresh via history.state without touching web storage', async () => {
    const first = renderWithNotifications(
      <GroupNewHarness capabilities={makeNewCapabilities({ actor: ALICE, generation: 'g-refresh' })} />,
    );
    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '刷新保留群' } });
    fireEvent.click(screen.getByRole('switch', { name: '周末小帮手 · Agent' }));
    window.dispatchEvent(new Event('beforeunload'));
    first.unmount();

    renderWithNotifications(
      <GroupNewHarness capabilities={makeNewCapabilities({ actor: ALICE, generation: 'g-refresh' })} />,
    );
    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    expect(screen.getByLabelText('群聊名称')).toHaveValue('刷新保留群');
    expect(within(screen.getByLabelText('已选成员')).getByText('已选 1 位')).toBeInTheDocument();
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it('does not replay creation or overwrite unsettled title when remounting in unknown state', async () => {
    const createGroup = vi.fn<GroupAdminApi['createGroup']>(async () => {
      throw new TransportError('network', 'DAEMON_UNAVAILABLE', 'dropped', { ...DIAGNOSTICS, dispatch: 'unknown' });
    });
    const caps = makeNewCapabilities({ actor: ALICE, generation: 'g-unk', createGroup });
    const first = renderWithNotifications(<GroupNewHarness capabilities={caps} />);

    await screen.findByRole('switch', { name: '周末小帮手 · Agent' });
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '未知群' } });
    fireEvent.click(screen.getByRole('switch', { name: '周末小帮手 · Agent' }));
    fireEvent.click(screen.getByRole('button', { name: '前往组织设置' }));
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
    expect(await screen.findByText('结果未知。')).toBeInTheDocument();
    expect(createGroup).toHaveBeenCalledTimes(1);
    first.unmount();

    renderWithNotifications(<GroupNewHarness capabilities={caps} />);
    expect(await screen.findByText('结果未知。')).toBeInTheDocument();
    expect(screen.getByLabelText('群聊名称')).toHaveValue('未知群');
    expect(screen.getByRole('button', { name: '取消' })).toBeDisabled();
    expect(createGroup).toHaveBeenCalledTimes(1);
  });

  it('surfaces cross-owner refusal on group create while preserving the same-owner path', async () => {
    const createGroup = vi.fn<GroupAdminApi['createGroup']>(async ({ title, members }) => {
      if (members.includes(ZHOU)) {
        throw new DomainError('UNSUPPORTED_TARGET', 'cross owner', null, DIAGNOSTICS);
      }
      return makeGroupDetail({ title });
    });
    const toast = vi.fn();
    const navigate = vi.fn();
    renderWithNotifications(<GroupNewHarness capabilities={makeNewCapabilities({ createGroup })} navigate={navigate} toast={toast} />);

    await screen.findByRole('switch', { name: '小周' });
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '评审群' } });
    fireEvent.click(screen.getByRole('switch', { name: '小周' }));
    fireEvent.click(screen.getByRole('switch', { name: '周末小帮手 · Agent' }));
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));

    expect(await screen.findByText(/无法核实此成员在当前群和组织中的身份/)).toBeInTheDocument();
    expect(toast).toHaveBeenCalledWith({ tone: 'error', text: '创建群聊暂不可用。' });
    expect(navigate).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '移除 小周' }));
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
    await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: GROUP_ID }));
    expect(createGroup).toHaveBeenLastCalledWith(expect.objectContaining({ members: [ASSISTANT_ID] }));
  });
});

describe('DEV-UI-04 group panel attribution, search, role actions and missing edits (#522 B08, B09; #455 J01, J03)', () => {
  it('shows factual owner, device and addedBy attribution, supports add-members search/cancel, and handles cross-owner refusal while preserving same-owner add', async () => {
    let members = [
      makeMember(ALICE, 'user', 'Alice', { manager: true, addedBy: ALICE }),
      makeMember(RESEARCH_ID, 'agent', 'Research', { addedBy: ALICE, address: RESEARCH_URI }),
    ];
    const orgId = 'org-acme';
    const scopedZhou = `org/${orgId}/${ZHOU}`;
    const addMember = vi.fn<GroupAdminApi['addMember']>(async ({ conversationId, member: targetId }) => {
      if (targetId === scopedZhou) {
        throw new DomainError('UNSUPPORTED_TARGET', 'cross owner', null, { ...DIAGNOSTICS, method: 'conversations.members.add' });
      }
      members = [...members, makeMember(targetId, 'agent', '周末小帮手', { addedBy: ALICE, address: ASSISTANT_URI })];
      return { conversationId, members, entryId: 'e-1' };
    });
    const caps: GuiCapabilities = {
      ...makeNewCapabilities(),
      groupAdmin: {
        createGroup: async () => makeGroupDetail({ members }),
        getGroup: async () => makeGroupDetail({ members, canManageMembers: true }),
        addMember,
        removeMember: async () => ({ conversationId: GROUP_ID, members, entryId: null }),
      },
    };
    const base = makeOrgSource([{ id: orgId, name: 'Acme' }]);
    const load = vi.fn();
    const source: OrgDomainSource = {
      initial: { ...base.initial, currentOrgId: orgId },
      createGateway: store => ({
        ...createUnwiredGateway(),
        async loadOrgDetail(id) {
          load(id);
          const detail = newOrgDetail();
          const common = { source: 'orgfs' as const, sync: 'synced' as const, machineIds: [], agentIds: [] };
          store.update(previous => ({
            ...previous,
            details: {
              [id]: {
                ...detail,
                people: [
                  { ...common, id: ALICE, account: 'alice', displayName: 'Alice', isMe: true,
                    role: 'owner', chatTargetId: 'user:u.ou_aaaaaaaaaaaaaaaa' },
                  { ...common, id: ZHOU, account: 'zhou', displayName: '小周', isMe: false,
                    role: 'member', chatTargetId: 'user:u.ou_bbbbbbbbbbbbbbbb' },
                ],
              },
            },
          }));
          return { kind: 'ok', value: undefined };
        },
      }),
    };
    renderWithNotifications(
      <OrgDomainProvider source={source}>
        <GroupPanelHarness capabilities={caps} ports={{ people: STATIC_PEOPLE }} />
      </OrgDomainProvider>,
    );

    expect(await screen.findByText('2 位成员')).toBeInTheDocument();
    const memberList = screen.getByRole('list', { name: '群聊成员' });
    expect(within(memberList).getByText(/Alice 的 Agent · 设备 mac-mini · 由你添加/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    await screen.findByRole('checkbox', { name: '周末小帮手' });
    expect(screen.queryByRole('checkbox', { name: 'Research' })).toBeNull();

    const search = screen.getByRole('searchbox', { name: '搜索成员' });
    expect(search.closest('.ui-field')).not.toBeNull();
    const selectedRegion = screen.getByLabelText('已选成员');
    fireEvent.change(search, { target: { value: '小周' } });
    await waitFor(() => expect(screen.getByRole('checkbox', { name: '小周' })).toBeEnabled());
    fireEvent.click(screen.getByRole('checkbox', { name: '小周' }));
    fireEvent.change(search, { target: { value: '周末小帮手' } });
    fireEvent.click(screen.getByRole('checkbox', { name: '周末小帮手' }));
    expect(within(selectedRegion).getByText('已选 2 位')).toBeInTheDocument();
    expect(within(selectedRegion).getByText('小周')).toBeInTheDocument();
    expect(within(selectedRegion).getByText('周末小帮手')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    expect(addMember).not.toHaveBeenCalled();
    expect(screen.getByRole('list', { name: '群聊成员' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    await waitFor(() => expect(screen.getByRole('checkbox', { name: '小周' })).toBeEnabled());
    expect(load.mock.calls).toEqual([[orgId], [orgId]]);
    expect(within(screen.getByLabelText('已选成员')).getByText('已选 0 位')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('checkbox', { name: '小周' }));
    fireEvent.click(screen.getByRole('checkbox', { name: '周末小帮手' }));
    fireEvent.click(screen.getByRole('button', { name: '下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '确认添加' }));

    expect(await screen.findByText(/无法核实此成员在当前群和组织中的身份/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重试' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '放弃' }));

    fireEvent.click(screen.getByRole('button', { name: '下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '确认添加' }));
    expect(await screen.findByText('3 位成员')).toBeInTheDocument();
    expect(addMember).toHaveBeenLastCalledWith(expect.objectContaining({ member: ASSISTANT_ID }));
    expect(addMember.mock.calls.map(([params]) => params.member)).toEqual([scopedZhou, ASSISTANT_ID]);
  });

  it('keeps applications private even when an ordinary member has the admission port', async () => {
    const addMember = vi.fn<GroupAdminApi['addMember']>();
    const admission = vi.fn<NonNullable<GroupAdminApi['admission']>>();
    const memberCaps: GuiCapabilities = {
      ...makeNewCapabilities({ actor: ZHOU }),
      groupAdmin: {
        createGroup: async () => makeGroupDetail(),
        getGroup: async () => makeGroupDetail({ self: ZHOU, canManageMembers: false }),
        addMember,
        admission,
        removeMember: async () => ({ conversationId: GROUP_ID, members: [], entryId: null }),
      },
    };
    renderWithNotifications(<GroupPanelHarness capabilities={memberCaps} ports={{ people: STATIC_PEOPLE }} />);
    expect(await screen.findByText('3 位成员')).toBeInTheDocument();
    expect(within(screen.getByRole('list', { name: '群聊成员' })).getAllByText(/由 Alice 添加/).length).toBe(2);
    expect(screen.queryByRole('button', { name: '管理成员' })).toBeNull();
    expect(screen.queryByText(/入群申请/)).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '申请带入 Agent' }));
    expectUnavailableToast('申请带入 Agent暂不可用。');
    expect(addMember).not.toHaveBeenCalled();
    expect(admission).not.toHaveBeenCalled();
  });

  it.each(['missing port', 'denied method'])('explains how to review before interaction with a %s', async reason => {
    const addMember = vi.fn<GroupAdminApi['addMember']>();
    const admission = vi.fn<NonNullable<GroupAdminApi['admission']>>();
    const caps = makeNewCapabilities({ addMember, admission: reason === 'missing port' ? undefined : admission });
    renderWithNotifications(<GroupPanelHarness capabilities={caps}
      canCall={method => reason !== 'denied method' || method !== 'conversations.admission'} />);
    expect(await screen.findByRole('button', { name: '管理成员' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '申请带入 Agent' })).toBeNull();
    expect(screen.queryByRole('button', { name: '审批入群申请' })).toBeNull();
    expect(screen.getByText(/当前会话无法审批入群申请/)).toHaveTextContent(
      /群创建者以管理员身份.*支持审批的客户端.*本群成员面板.*「审批入群申请」/,
    );
    expect(screen.queryByText('暂时没有入群申请')).toBeNull();
    expect(admission).not.toHaveBeenCalled();
    expect(addMember).not.toHaveBeenCalled();
  });

  it('shows the applicant, target group and one-time approval only after a manager requests the list', async () => {
    const admission = vi.fn<NonNullable<GroupAdminApi['admission']>>().mockResolvedValue({
      ok: true,
      items: [{
        request: 'a'.repeat(32), applicant: 'user:lin', recipient: RESEARCH_URI,
        title: '周末协作', state: 'pending', expiresAt: 0,
      }],
    });
    renderWithNotifications(<GroupPanelHarness capabilities={makeNewCapabilities({ admission })} />);
    const review = await screen.findByRole('button', { name: '审批入群申请' });
    expect(admission).not.toHaveBeenCalled();
    expect(screen.queryByText(/无法审批入群申请/)).toBeNull();
    fireEvent.click(review);
    expect(await screen.findByText('user:lin 申请加入「周末协作」')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '预批一次（60 秒）' })).toBeEnabled();
    expect(admission).toHaveBeenCalledExactlyOnceWith({ action: 'list', conversationId: GROUP_ID });
  });

  it.each(['consumed', 'expired', 'revoked'] as const)('observes %s without repeating a grant or adding a member', async state => {
    const row = { request: 'a'.repeat(32), applicant: 'user:lin', recipient: RESEARCH_URI,
      title: '周末协作', expiresAt: Date.now() + 60_000 };
    const admission = vi.fn<NonNullable<GroupAdminApi['admission']>>()
      .mockResolvedValueOnce({ ok: true, items: [{ ...row, state: 'pending' }] })
      .mockResolvedValueOnce({ ok: true, items: [] })
      .mockResolvedValueOnce({ ok: true, items: [{ ...row, state: 'approved' }] })
      .mockResolvedValue({ ok: true, items: [{ ...row, state }] });
    const caps = makeNewCapabilities({ admission });
    const getGroup = vi.spyOn(caps.groupAdmin!, 'getGroup')
      .mockResolvedValueOnce(makeGroupDetail())
      .mockResolvedValue(makeGroupDetail({ members: [...makeGroupDetail().members, makeMember('user:lin', 'user', '小林')] }));
    renderWithNotifications(<GroupPanelHarness capabilities={caps} />);
    fireEvent.click(await screen.findByRole('button', { name: '审批入群申请' }));
    const approve = await screen.findByRole('button', { name: '预批一次（60 秒）' });
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.click(approve); });
      expect(screen.getByText(/已预批/)).toHaveTextContent(/等待.*接待/);
      await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
      if (state === 'consumed') {
        expect(screen.getByText('已入群')).toBeVisible();
        expect(within(screen.getByRole('list', { name: '群聊成员' })).getByText('小林')).toBeVisible();
      } else if (state === 'expired') expect(screen.getByText(/60 秒内未完成/)).toHaveTextContent(/重新申请/);
      else expect(screen.getByText('已撤销')).toBeVisible();
      expect(getGroup).toHaveBeenCalledTimes(state === 'consumed' ? 2 : 1);
      await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
      expect(admission.mock.calls.map(([p]) => p.action)).toEqual(['list', 'approve', 'list', 'list']);
    } finally {
      vi.useRealTimers();
    }
  });

  it('distinguishes a failed read from an empty list and lets the manager retry', async () => {
    const admission = vi.fn<NonNullable<GroupAdminApi['admission']>>()
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce({ ok: true, items: [] });
    renderWithNotifications(<GroupPanelHarness capabilities={makeNewCapabilities({ admission })} />);
    fireEvent.click(await screen.findByRole('button', { name: '审批入群申请' }));
    expect(await screen.findByText(/暂时无法确认审批状态/)).toBeInTheDocument();
    expect(screen.queryByText('暂时没有入群申请')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '刷新申请' }));
    expect(await screen.findByText('暂时没有入群申请')).toBeInTheDocument();
    expect(screen.queryByText(/暂时无法确认审批状态/)).toBeNull();
    expect(admission).toHaveBeenCalledTimes(2);
    expect(admission).toHaveBeenLastCalledWith({ action: 'list', conversationId: GROUP_ID });
  });

  it('reports unavailable warning on missing group title and avatar edits without mutating title or navigating', async () => {
    const navigate = vi.fn();
    const caps: GuiCapabilities = {
      ...makeNewCapabilities(),
      groupAdmin: {
        createGroup: async () => makeGroupDetail(),
        getGroup: async () => makeGroupDetail({ title: '原群名' }),
        addMember: async () => ({ conversationId: GROUP_ID, members: [], entryId: null }),
        removeMember: async () => ({ conversationId: GROUP_ID, members: [], entryId: null }),
      },
    };
    renderWithNotifications(
      <GroupPanelHarness capabilities={caps} ports={{}} canChangeAvatar={false} navigate={navigate} />,
    );

    fireEvent.click(await screen.findByRole('button', { name: '编辑' }));
    fireEvent.click(screen.getByRole('button', { name: '更换头像' }));
    expectUnavailableToast('更换群头像暂不可用。');
    expect(navigate).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '关闭提示' }));
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: '伪改名' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    expectUnavailableToast('修改群聊名称暂不可用。');

    fireEvent.click(screen.getByRole('button', { name: '返回' }));
    expect(screen.getByRole('heading', { name: '原群名' })).toBeInTheDocument();
  });
});
