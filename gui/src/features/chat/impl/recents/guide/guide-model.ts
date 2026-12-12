/**
 * Decision record (DEV-UI-07 collaboration guide, 2026-12-12):
 * - Pure model for the four first-release #522 collaboration guide cards (F09 org, F10/F11 invite,
 *   F12 create-group, B08 add-agent-to-group).
 * - Eligibility reads confirmed facts only: unwired, loading, error and unknown states never produce
 *   cards by guessing empty orgs, empty member rosters or empty group lists.
 * - Permissions (`role === 'owner'`, `canManageMembers === true`, served catalog methods) are checked
 *   explicitly and never inferred from visibility.
 * - Close/reopen persistence merges into the current navigation history entry (`history.replaceState`
 *   with no URL change) under a dedicated namespace key, avoiding browser storage accesses and never
 *   overwriting unrelated history state.
 */
import type { AgentDirectoryRow } from '../../../../agents';
import { buildGroupMemberCandidates, type GroupHead } from '../../../../chat-channels';
import type { SessionTarget } from '../../../../../state/gui-view-model';

export type CollaborationGuideCardId =
  | 'join-or-create-org'
  | 'invite-members'
  | 'create-group'
  | 'add-agent-to-group';

export interface CollaborationGuideCard {
  readonly id: CollaborationGuideCardId;
  readonly body: string;
  readonly actionLabel: string;
}

export interface CollaborationGuideFacts {
  readonly authenticated: boolean;
  readonly orgStatus: 'unwired' | 'loading' | 'ready' | 'error';
  readonly orgCount: number | null;
  readonly canJoinOrCreateOrg: boolean;
  readonly activeOrgId: string | null;
  readonly activeOrgIsOwner: boolean;
  readonly activeOrgOtherMemberCount: number | null;
  readonly canInviteMembers: boolean;
  readonly chatStatus: 'unavailable' | 'loading' | 'ready' | 'error';
  readonly groupsUnknown: boolean;
  readonly groupCount: number | null;
  readonly canCreateGroup: boolean;
  readonly targetGroupId: string | null;
  readonly canManageTargetGroup: boolean;
  readonly canAddGroupMember: boolean;
  readonly unaddedOwnAgentCount: number;
}

export interface OwnAgentIdsInput {
  readonly targets: readonly Pick<SessionTarget, 'id' | 'agentId' | 'kind'>[];
  readonly hasAgentDirectory: boolean;
  readonly agentDirectoryReady: boolean;
  readonly agentDirectoryRows: readonly AgentDirectoryRow[];
  readonly selfActor?: string | null;
}

export const COLLABORATION_GUIDE_HISTORY_KEY = 'mobe.collaborationGuideDismissed';

const GUIDE_CARD_CATALOG: Readonly<Record<CollaborationGuideCardId, CollaborationGuideCard>> = {
  'join-or-create-org': {
    id: 'join-or-create-org',
    body: '加入同一个组织，找到一起做事的人。',
    actionLabel: '加入或创建组织',
  },
  'invite-members': {
    id: 'invite-members',
    body: '发个邀请链接，让对方加入你的组织。',
    actionLabel: '邀请成员',
  },
  'create-group': {
    id: 'create-group',
    body: '建个群，把人和助手聚在一起聊件事。',
    actionLabel: '创建群聊',
  },
  'add-agent-to-group': {
    id: 'add-agent-to-group',
    body: '把助手带进群，群里的人就能直接提问。',
    actionLabel: '添加到群聊',
  },
};

export function selectCollaborationGuideCards(
  facts: CollaborationGuideFacts,
): readonly CollaborationGuideCard[] {
  if (!facts.authenticated) return [];
  const cards: CollaborationGuideCard[] = [];

  if (
    facts.orgStatus === 'ready'
    && facts.orgCount === 0
    && facts.canJoinOrCreateOrg
  ) {
    cards.push(GUIDE_CARD_CATALOG['join-or-create-org']);
  }

  if (
    facts.orgStatus === 'ready'
    && facts.activeOrgId !== null
    && facts.activeOrgIsOwner
    && facts.activeOrgOtherMemberCount === 0
    && facts.canInviteMembers
  ) {
    cards.push(GUIDE_CARD_CATALOG['invite-members']);
  }

  if (
    facts.chatStatus === 'ready'
    && !facts.groupsUnknown
    && facts.groupCount === 0
    && facts.canCreateGroup
  ) {
    cards.push(GUIDE_CARD_CATALOG['create-group']);
  }

  if (
    facts.chatStatus === 'ready'
    && !facts.groupsUnknown
    && facts.groupCount !== null
    && facts.groupCount > 0
    && facts.targetGroupId !== null
    && facts.canManageTargetGroup
    && facts.canAddGroupMember
    && facts.unaddedOwnAgentCount > 0
  ) {
    cards.push(GUIDE_CARD_CATALOG['add-agent-to-group']);
  }

  return cards;
}

export function mergeGuideGroups(
  listedGroups: readonly GroupHead[],
  createdGroups: readonly GroupHead[],
): readonly GroupHead[] {
  const byId = new Map<string, GroupHead>();
  for (const group of [...listedGroups, ...createdGroups]) {
    const existing = byId.get(group.conversationId);
    if (!existing || existing.lastMessageAtMs < group.lastMessageAtMs) {
      byId.set(group.conversationId, group);
    }
  }
  return [...byId.values()].sort(
    (a, b) => b.lastMessageAtMs - a.lastMessageAtMs || a.conversationId.localeCompare(b.conversationId),
  );
}

export function resolveTargetGroupId(
  selectedId: string | null,
  listedGroups: readonly GroupHead[],
  createdGroups: readonly GroupHead[],
): string | null {
  const merged = mergeGuideGroups(listedGroups, createdGroups);
  if (merged.length === 0) return null;
  if (selectedId && merged.some((group) => group.conversationId === selectedId)) {
    return selectedId;
  }
  return merged[0]?.conversationId ?? null;
}

function bareOwner(actor: string | null | undefined): string | null {
  if (!actor) return null;
  const trimmed = actor.trim();
  if (!trimmed) return null;
  return trimmed.startsWith('user:') ? trimmed.slice('user:'.length) : trimmed;
}

function targetOwner(uri: string): string | null {
  if (!uri.startsWith('agent:')) return null;
  const parts = uri.split(':');
  return parts.length >= 2 && parts[1] ? parts[1] : null;
}

export function extractOwnAgentIds(input: OwnAgentIdsInput): readonly string[] {
  if (input.hasAgentDirectory) {
    if (!input.agentDirectoryReady) return [];
    return buildGroupMemberCandidates(input.targets, input.agentDirectoryRows).map((row) => row.memberId);
  }
  const selfOwner = bareOwner(input.selfActor);
  const ids: string[] = [];
  const seen = new Set<string>();
  for (const target of input.targets) {
    if (target.kind !== 'agent') continue;
    const memberId = typeof target.agentId === 'string' ? target.agentId.trim() : '';
    if (!memberId || seen.has(memberId)) continue;
    const owner = targetOwner(target.id);
    if (selfOwner && owner && owner !== selfOwner) continue;
    seen.add(memberId);
    ids.push(memberId);
  }
  return ids;
}

export function stepGuideIndex(current: number, delta: number, count: number): number {
  if (count <= 1) return 0;
  const normalized = ((current % count) + count) % count;
  return (normalized + delta + count) % count;
}

function historyScopeKey(scope?: string | null): string {
  const normalized = scope?.trim();
  return normalized || 'default';
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function readGuideDismissed(scope?: string | null): boolean {
  try {
    if (typeof window === 'undefined' || !window.history) return false;
    const state = window.history.state;
    if (!isPlainRecord(state)) return false;
    const bucket = state[COLLABORATION_GUIDE_HISTORY_KEY];
    if (!isPlainRecord(bucket)) return false;
    return bucket[historyScopeKey(scope)] === true;
  } catch {
    return false;
  }
}

export function writeGuideDismissed(dismissed: boolean, scope?: string | null): void {
  try {
    if (typeof window === 'undefined' || !window.history || typeof window.history.replaceState !== 'function') {
      return;
    }
    const existingState = window.history.state;
    if (existingState !== null && existingState !== undefined && !isPlainRecord(existingState)) {
      return;
    }
    const baseState: Record<string, unknown> = isPlainRecord(existingState) ? { ...existingState } : {};
    const existingBucket = baseState[COLLABORATION_GUIDE_HISTORY_KEY];
    const nextBucket: Record<string, unknown> = isPlainRecord(existingBucket) ? { ...existingBucket } : {};
    const key = historyScopeKey(scope);
    if (dismissed) {
      nextBucket[key] = true;
    } else {
      delete nextBucket[key];
    }
    if (Object.keys(nextBucket).length > 0) {
      baseState[COLLABORATION_GUIDE_HISTORY_KEY] = nextBucket;
    } else {
      delete baseState[COLLABORATION_GUIDE_HISTORY_KEY];
    }
    window.history.replaceState(baseState, '');
  } catch {
    return;
  }
}
