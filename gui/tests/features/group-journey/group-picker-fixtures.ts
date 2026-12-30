import { createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import type { AgentsApi } from '../../../src/features/agents';
import type { GroupAdminApi, GroupDetail, GroupMember, MessageReadApi } from '../../../src/features/chat-channels';
import { UNWIRED_SNAPSHOT, createUnwiredGateway, type OrgDomainSource } from '../../../src/features/org';
import { GROUP_ID } from './group-harness';

export const ALICE = 'user:alice';
export const ZHOU = 'user:zhou';
export const RESEARCH_ID = 'a.researchaaaaaaaaaaaaaaaaaa';
export const ASSISTANT_ID = 'a.assistantaaaaaaaaaaaaaaaaa';
const REMOVED_ID = 'a.removedaaaaaaaaaaaaaaaaaaa';
export const RESEARCH_URI = 'agent:alice:mac-mini:research';
export const ASSISTANT_URI = 'agent:alice:mac-mini:assistant';
const REMOVED_URI = 'agent:alice:mac-mini:removed';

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

export function makeMember(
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

export function makeGroupDetail(overrides: Partial<GroupDetail> = {}): GroupDetail {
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

export function makeOrgSource(orgs: readonly { id: string; name: string }[]): OrgDomainSource {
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

export function makeNewCapabilities(options: {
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
