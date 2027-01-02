/**
 * Decision record (DEV-UI-07 collaboration guide, 2026-12-12):
 * - Connects sidebar collaboration guide cards to the existing org domain, shared connected chat
 *   directory, shared group admin controller and agent directory without introducing new APIs or
 *   duplicate requests.
 * - Agent directory polling and group member reads are enabled only when the user already has a
 *   group and `conversations.members.add` permission, keeping mobile and empty-group sessions free
 *   of extra RPCs.
 * - Every card action is guarded at click time and reports refusals through `useNotifyUnavailable`
 *   without navigating or opening dialogs/panels.
 */
import { useCallback, useEffect, useMemo, useRef, useSyncExternalStore } from 'react';
import type { GuiCapabilities } from '../../../../../app/capabilities';
import { useNotifyUnavailable } from '../../../../../components/notifications';
import type { GuiRoute, ObjectPanelSubject, ShellPopover } from '../../../../../state/routes';
import { useAgentDirectory } from '../../../../agents';
import { resolveViewedOrgId, useOrgDomain } from '../../../../org';
import { useSharedConnectedChat } from '../../controller/shared-connected-chat';
import { useSharedGroupAdmin } from '../../controller/shared-group-admin';
import {
  extractOwnAgentIds,
  mergeGuideGroups,
  resolveTargetGroupId,
  selectCollaborationGuideCards,
  type CollaborationGuideCard,
} from './guide-model';

const noSubscription = () => () => {};
const noSnapshot = () => null;

export interface CollaborationGuideShell {
  readonly route: GuiRoute;
  readonly navigate: (route: GuiRoute) => void;
  readonly openPanel: (subject: ObjectPanelSubject | null) => void;
  readonly openPopover: (popover: ShellPopover) => void;
  readonly currentOrgId: string | null;
}

export interface CollaborationGuideAccess {
  readonly org: boolean;
  readonly groupNew: boolean;
}

export interface ConnectedCollaborationGuideInput {
  readonly shell: CollaborationGuideShell;
  readonly capabilities: GuiCapabilities;
  readonly canCall: (method: string) => boolean;
  readonly authenticated: boolean;
  readonly selectedId: string | null;
  readonly sessionIdentity?: string | null;
  readonly access: CollaborationGuideAccess;
}

export interface ConnectedCollaborationGuideResult {
  readonly cards: readonly CollaborationGuideCard[];
  readonly storageScope: string | null;
  readonly onAction: (card: CollaborationGuideCard) => void;
}

type UnavailableReporter = ReturnType<typeof useNotifyUnavailable>;

export function useCollaborationGuide(
  input: ConnectedCollaborationGuideInput,
): ConnectedCollaborationGuideResult {
  const { shell, capabilities, canCall, authenticated, selectedId, sessionIdentity, access } = input;
  const notifyUnavailable = useNotifyUnavailable();
  const notifyRef = useRef<UnavailableReporter>(notifyUnavailable);
  notifyRef.current = notifyUnavailable;
  const report = useCallback<UnavailableReporter>((subject, detail) => notifyRef.current(subject, detail), []);

  const orgDomain = useOrgDomain();
  const orgSnapshot = orgDomain.snapshot;
  const activeOrgId = orgSnapshot.status === 'ready'
    ? resolveViewedOrgId(shell.currentOrgId, orgSnapshot)
    : null;
  const activeOrg = activeOrgId !== null && orgSnapshot.orgs !== null
    ? (orgSnapshot.orgs.find((org) => org.id === activeOrgId) ?? null)
    : null;
  const activeOrgPeople = activeOrgId !== null ? (orgSnapshot.details[activeOrgId]?.people ?? null) : null;
  const activeOrgOtherMemberCount = activeOrgPeople !== null
    ? activeOrgPeople.filter((person) => !person.isMe).length
    : null;

  const canCreateOrg = orgDomain.refusal('createOrg') === null;
  const canJoinByLink = orgDomain.refusal('joinByLink') === null;
  const canRequestJoin = Boolean(orgDomain.gateway.requestJoin) && orgDomain.refusal('requestJoin') === null;
  const canJoinOrCreateOrg = orgSnapshot.status === 'ready' && (canCreateOrg || canJoinByLink || canRequestJoin);
  const canInviteMembers = access.org && orgDomain.refusal('createInvite') === null;

  const chatController = useSharedConnectedChat(capabilities, report);
  const chatSnapshot = useSyncExternalStore(
    chatController?.subscribe ?? noSubscription,
    chatController?.getSnapshot ?? noSnapshot,
  );
  const { controller: groupAdmin, snapshot: groupAdminSnapshot } = useSharedGroupAdmin(
    capabilities.groupAdmin,
    report,
  );

  const allGroups = useMemo(
    () => mergeGuideGroups(chatSnapshot?.groups ?? [], groupAdminSnapshot.createdGroups),
    [chatSnapshot?.groups, groupAdminSnapshot.createdGroups],
  );
  const targetGroupId = useMemo(
    () => resolveTargetGroupId(selectedId, chatSnapshot?.groups ?? [], groupAdminSnapshot.createdGroups),
    [selectedId, chatSnapshot?.groups, groupAdminSnapshot.createdGroups],
  );

  const canCreateGroup = access.groupNew && Boolean(capabilities.groupAdmin) && canCall('conversations.create');
  const canAddGroupMember = Boolean(capabilities.groupAdmin) && canCall('conversations.members.add');
  const needsAgentCheck = authenticated
    && chatSnapshot?.status === 'ready'
    && chatSnapshot.groupsUnknown !== true
    && allGroups.length > 0
    && canAddGroupMember;

  const hasAgentDirectory = capabilities.agents?.list !== undefined;
  const agentDirectory = useAgentDirectory(needsAgentCheck && hasAgentDirectory ? capabilities.agents : undefined);

  const ownAgentIds = useMemo(
    () => (needsAgentCheck
      ? extractOwnAgentIds({
        targets: chatSnapshot?.targets ?? [],
        hasAgentDirectory,
        agentDirectoryReady: agentDirectory.status === 'ready',
        agentDirectoryRows: agentDirectory.rows,
        selfActor: capabilities.chatSession?.actor ?? sessionIdentity ?? null,
      })
      : []),
    [
      needsAgentCheck,
      chatSnapshot?.targets,
      hasAgentDirectory,
      agentDirectory.status,
      agentDirectory.rows,
      capabilities.chatSession?.actor,
      sessionIdentity,
    ],
  );

  const shouldCheckTargetGroup = needsAgentCheck
    && ownAgentIds.length > 0
    && targetGroupId !== null
    && canCall('conversations.get');

  useEffect(() => {
    if (!shouldCheckTargetGroup || !targetGroupId || !groupAdmin) return;
    const existing = groupAdmin.getSnapshot().groups[targetGroupId];
    if (existing?.status === 'error') return;
    void groupAdmin.ensureMembersLoaded(targetGroupId, { requireManagementPermission: true });
  }, [shouldCheckTargetGroup, targetGroupId, groupAdmin]);

  const targetEntry = targetGroupId !== null ? groupAdminSnapshot.groups[targetGroupId] : undefined;
  const targetDetail = targetEntry?.detail;
  const canManageTargetGroup = targetDetail?.canManageMembers === true;

  const unaddedOwnAgentCount = useMemo(() => {
    if (!targetDetail || ownAgentIds.length === 0) return 0;
    const present = new Set(targetDetail.members.map((member) => member.memberId));
    return ownAgentIds.filter((id) => !present.has(id)).length;
  }, [targetDetail, ownAgentIds]);

  const cards = useMemo(
    () => selectCollaborationGuideCards({
      authenticated,
      orgStatus: orgSnapshot.status,
      orgCount: orgSnapshot.orgs ? orgSnapshot.orgs.length : null,
      canJoinOrCreateOrg,
      activeOrgId,
      activeOrgIsOwner: activeOrg?.role === 'owner',
      activeOrgOtherMemberCount,
      canInviteMembers,
      chatStatus: chatSnapshot ? chatSnapshot.status : 'unavailable',
      groupsUnknown: chatSnapshot?.groupsUnknown === true,
      groupCount: chatSnapshot ? allGroups.length : null,
      canCreateGroup,
      targetGroupId,
      canManageTargetGroup,
      canAddGroupMember,
      unaddedOwnAgentCount,
    }),
    [
      authenticated,
      orgSnapshot.status,
      orgSnapshot.orgs,
      canJoinOrCreateOrg,
      activeOrgId,
      activeOrg?.role,
      activeOrgOtherMemberCount,
      canInviteMembers,
      chatSnapshot,
      allGroups.length,
      canCreateGroup,
      targetGroupId,
      canManageTargetGroup,
      canAddGroupMember,
      unaddedOwnAgentCount,
    ],
  );

  const onAction = useCallback((card: CollaborationGuideCard) => {
    switch (card.id) {
      case 'join-or-create-org': {
        const createRefusal = orgDomain.refusal('createOrg');
        const joinRefusal = orgDomain.refusal('joinByLink');
        const requestAllowed = Boolean(orgDomain.gateway.requestJoin) && orgDomain.refusal('requestJoin') === null;
        if (orgSnapshot.status !== 'ready' || (createRefusal !== null && joinRefusal !== null && !requestAllowed)) {
          report(card.actionLabel, createRefusal ?? joinRefusal ?? { source: 'org.create' });
          return;
        }
        shell.openPopover('org-dialog');
        return;
      }
      case 'invite-members': {
        if (!access.org || activeOrgId === null || activeOrg?.role !== 'owner') {
          report(card.actionLabel, { source: 'org.invite' });
          return;
        }
        if (!orgDomain.guard(card.actionLabel, 'createInvite')) return;
        shell.navigate({ page: 'org', orgId: activeOrgId, tab: 'invites' });
        return;
      }
      case 'create-group': {
        if (!access.groupNew || !capabilities.groupAdmin || !canCall('conversations.create')) {
          report(card.actionLabel, { source: 'conversations.create' });
          return;
        }
        shell.navigate({ page: 'group-new' });
        return;
      }
      case 'add-agent-to-group': {
        if (
          !capabilities.groupAdmin
          || !canCall('conversations.members.add')
          || targetGroupId === null
          || !canManageTargetGroup
        ) {
          report(card.actionLabel, { source: 'conversations.members.add' });
          return;
        }
        if (shell.route.page !== 'chat' || shell.route.conversationId !== targetGroupId) {
          shell.navigate({ page: 'chat', conversationId: targetGroupId, ...(activeOrgId ? { orgId: activeOrgId } : {}) });
        }
        shell.openPanel({ kind: 'group', conversationId: targetGroupId, addMembers: true });
        return;
      }
    }
  }, [
    access.groupNew,
    access.org,
    activeOrg?.role,
    activeOrgId,
    canCall,
    canJoinOrCreateOrg,
    canManageTargetGroup,
    capabilities.groupAdmin,
    orgDomain,
    report,
    shell,
    targetGroupId,
  ]);

  const storageScope = capabilities.chatSession?.actor ?? sessionIdentity ?? null;

  return { cards, storageScope, onAction };
}
