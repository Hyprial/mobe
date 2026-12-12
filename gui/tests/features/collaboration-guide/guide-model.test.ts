/**
 * Decision record (DEV-UI-07 collaboration guide, 2026-12-12):
 * - Pins pure eligibility, ordering and data-honesty rules for #522 F09-F12, B08 and B09.
 * - Loading, error, unwired and unknown states never fabricate empty orgs, empty member lists or empty groups.
 * - Management permissions (`role === 'owner'`, `canManageMembers === true`) and own-agent ownership are never
 *   inferred from visibility alone.
 */
import { afterEach, describe, expect, it } from 'vitest';
import {
  COLLABORATION_GUIDE_HISTORY_KEY,
  extractOwnAgentIds,
  readGuideDismissed,
  resolveTargetGroupId,
  selectCollaborationGuideCards,
  stepGuideIndex,
  writeGuideDismissed,
  type CollaborationGuideFacts,
} from '../../../src/features/chat/impl/recents/guide/guide-model';

function baseFacts(overrides: Partial<CollaborationGuideFacts> = {}): CollaborationGuideFacts {
  return {
    authenticated: true,
    orgStatus: 'ready',
    orgCount: 0,
    canJoinOrCreateOrg: true,
    activeOrgId: null,
    activeOrgIsOwner: false,
    activeOrgOtherMemberCount: null,
    canInviteMembers: false,
    chatStatus: 'ready',
    groupsUnknown: false,
    groupCount: 0,
    canCreateGroup: true,
    targetGroupId: null,
    canManageTargetGroup: false,
    canAddGroupMember: false,
    unaddedOwnAgentCount: 0,
    ...overrides,
  };
}

describe('selectCollaborationGuideCards', () => {
  it('shows join-or-create org first and create-group second when user has no org and no group (F09, F12)', () => {
    const cards = selectCollaborationGuideCards(baseFacts());
    expect(cards.map((card) => ({ id: card.id, body: card.body, actionLabel: card.actionLabel }))).toEqual([
      {
        id: 'join-or-create-org',
        body: '加入同一个组织，找到一起做事的人。',
        actionLabel: '加入或创建组织',
      },
      {
        id: 'create-group',
        body: '建个群，把人和助手聚在一起聊件事。',
        actionLabel: '创建群聊',
      },
    ]);
  });

  it('drops org card and prioritizes invite-members once org is created with no other members (F09 -> F10)', () => {
    const cards = selectCollaborationGuideCards(baseFacts({
      orgCount: 1,
      activeOrgId: 'group-acme',
      activeOrgIsOwner: true,
      activeOrgOtherMemberCount: 0,
      canInviteMembers: true,
    }));
    expect(cards.map((card) => card.id)).toEqual(['invite-members', 'create-group']);
    expect(cards[0]?.body).toBe('发个邀请链接，让对方加入你的组织。');
    expect(cards[0]?.actionLabel).toBe('邀请成员');
  });

  it('drops invite-members once another member joins, leaving single create-group card (F11 -> F12)', () => {
    const cards = selectCollaborationGuideCards(baseFacts({
      orgCount: 1,
      activeOrgId: 'group-acme',
      activeOrgIsOwner: true,
      activeOrgOtherMemberCount: 1,
      canInviteMembers: true,
    }));
    expect(cards.map((card) => card.id)).toEqual(['create-group']);
  });

  it('shows add-agent-to-group when user has a managed group and an unadded own agent (B08)', () => {
    const cards = selectCollaborationGuideCards(baseFacts({
      orgCount: 1,
      activeOrgId: 'group-acme',
      activeOrgIsOwner: true,
      activeOrgOtherMemberCount: 1,
      canInviteMembers: true,
      groupCount: 1,
      targetGroupId: 'g.review',
      canManageTargetGroup: true,
      canAddGroupMember: true,
      unaddedOwnAgentCount: 1,
    }));
    expect(cards.map((card) => ({ id: card.id, body: card.body, actionLabel: card.actionLabel }))).toEqual([
      {
        id: 'add-agent-to-group',
        body: '把助手带进群，群里的人就能直接提问。',
        actionLabel: '添加到群聊',
      },
    ]);
  });

  it('returns no cards when unauthenticated or when org/chat states are unwired, loading, error or unknown', () => {
    expect(selectCollaborationGuideCards(baseFacts({ authenticated: false }))).toEqual([]);
    expect(selectCollaborationGuideCards(baseFacts({
      orgStatus: 'loading',
      chatStatus: 'loading',
    }))).toEqual([]);
    expect(selectCollaborationGuideCards(baseFacts({
      orgStatus: 'error',
      chatStatus: 'error',
    }))).toEqual([]);
    expect(selectCollaborationGuideCards(baseFacts({
      orgStatus: 'unwired',
      chatStatus: 'unavailable',
    }))).toEqual([]);
    expect(selectCollaborationGuideCards(baseFacts({
      orgCount: 1,
      activeOrgId: 'group-acme',
      activeOrgIsOwner: true,
      activeOrgOtherMemberCount: null,
      canInviteMembers: true,
      groupsUnknown: true,
    }))).toEqual([]);
  });

  it('respects permissions strictly: non-owner never gets invite card and non-manager never gets add card (B09)', () => {
    const cards = selectCollaborationGuideCards(baseFacts({
      orgCount: 1,
      activeOrgId: 'group-acme',
      activeOrgIsOwner: false,
      activeOrgOtherMemberCount: 0,
      canInviteMembers: true,
      groupCount: 1,
      targetGroupId: 'g.review',
      canManageTargetGroup: false,
      canAddGroupMember: true,
      unaddedOwnAgentCount: 2,
    }));
    expect(cards).toEqual([]);
  });
});

describe('resolveTargetGroupId, extractOwnAgentIds and stepGuideIndex', () => {
  const groups = [
    { conversationId: 'g.older', title: '旧群', memberCount: 2, lastMessageAtMs: 1000 },
    { conversationId: 'g.newer', title: '新群', memberCount: 3, lastMessageAtMs: 2000 },
  ];

  it('prefers the currently open group and falls back to the newest group', () => {
    expect(resolveTargetGroupId('g.older', groups, [])).toBe('g.older');
    expect(resolveTargetGroupId('c.direct', groups, [])).toBe('g.newer');
    expect(resolveTargetGroupId(null, groups, [])).toBe('g.newer');
    expect(resolveTargetGroupId(null, [], [])).toBeNull();
  });

  it('isolates own agents from another owner when agent directory is absent', () => {
    const ids = extractOwnAgentIds({
      targets: [
        { id: 'agent:alice:node:weekend', agentId: 'a.weekend', kind: 'agent' },
        { id: 'agent:zhou:node:code', agentId: 'a.code', kind: 'agent' },
      ],
      hasAgentDirectory: false,
      agentDirectoryReady: false,
      agentDirectoryRows: [],
      selfActor: 'user:alice',
    });
    expect(ids).toEqual(['a.weekend']);
  });

  it('wraps pagination index cleanly across multiple cards and stays 0 on single card', () => {
    expect(stepGuideIndex(0, 1, 2)).toBe(1);
    expect(stepGuideIndex(1, 1, 2)).toBe(0);
    expect(stepGuideIndex(0, -1, 2)).toBe(1);
    expect(stepGuideIndex(0, 1, 1)).toBe(0);
    expect(stepGuideIndex(0, -1, 1)).toBe(0);
  });
});

describe('history state dismiss persistence', () => {
  afterEach(() => {
    window.history.replaceState(null, '');
  });

  it('merges into existing history state per scope without changing URL or touching browser storage', () => {
    const initialHref = window.location.href;
    window.history.replaceState({ routeMeta: 'preserved' }, '');

    writeGuideDismissed(true, 'user:alice');
    writeGuideDismissed(true, 'user:zhou');

    expect(window.location.href).toBe(initialHref);
    expect(readGuideDismissed('user:alice')).toBe(true);
    expect(readGuideDismissed('user:zhou')).toBe(true);
    expect(window.history.state).toEqual({
      routeMeta: 'preserved',
      [COLLABORATION_GUIDE_HISTORY_KEY]: {
        'user:alice': true,
        'user:zhou': true,
      },
    });

    writeGuideDismissed(false, 'user:alice');
    expect(readGuideDismissed('user:alice')).toBe(false);
    expect(readGuideDismissed('user:zhou')).toBe(true);
    expect(window.history.state).toEqual({
      routeMeta: 'preserved',
      [COLLABORATION_GUIDE_HISTORY_KEY]: {
        'user:zhou': true,
      },
    });
  });

  it('leaves non-object history state untouched instead of overwriting it', () => {
    window.history.replaceState('opaque-entry', '');
    writeGuideDismissed(true, 'user:alice');
    expect(window.history.state).toBe('opaque-entry');
    expect(readGuideDismissed('user:alice')).toBe(false);
  });
});
