/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §2.3, §2.6, §2.7, layer A):
 * - One hook feeds the one chat view for direct chats and groups. A direct chat wraps the connection's shared
 *   `ConnectedChatController` (the recent list reads the same one); a group wraps `GroupChatController` and
 *   `GroupSendController`. Controllers keep their lifecycle, receipts, history paging and recovery unchanged; the
 *   hook only selects, projects the snapshots into `ChatViewModel` and maps actions back.
 * - The route names the conversation. The route is applied to the controllers once per change; a target route
 *   moves to the conversation's document id once one is known, and the route it leaves is not re-applied while
 *   that navigation is on its way. Only pending reads show loading. An unlisted recipient is retryable after the
 *   directory resolves. The landing route closes the open conversation.
 * - The subject shown is the controller's active conversation only when it matches the route, so a stale
 *   selection never flashes under a new route.
 * - Actions exist only when their port does: no send without the send port and a trusted identity, no older page
 *   without a cursor, no lookup without a recovery key. A group the reader is not in has no send.
 * - Direct-chat recovery stays the controller's: look up by the original key or drop the key; never resend. A
 *   group post with an unknown result keeps its notice until dismissed.
 * - Without the chat ports there is no controller; the view then shows the landing with a notice, never data.
 * - (layer B, P1-plan §1.7, §1.8) A group the reader can post to has mentions and quotes; a direct chat has
 *   neither until the contract records a direct reply. Members come from `GroupAdminController`, read once when
 *   the list first opens; without the admin port there is no list. A member update prunes mentions to current
 *   members. Editing the draft keeps only the mentions whose `@Name` is still in it. Candidate names, the inserted
 *   `@Name` and the names a sent message shows all come from `resolveMemberName`, so they agree.
 * - Quoting an agent's message pre-selects the agent (the send controller's rule) and puts `@Name ` in front of
 *   the draft, so the draft shows every mention that will be sent.
 * - The route's `focusMessageId` passes to the view unchanged; finding the message is the stream's.
 * - (main-agent S3a, 2026-12-20) The projection passes through `useMainAgentChat`, which changes only the main
 *   Agent's direct conversation (local contact quick action, harness prompt, quick actions).
 * - (#1896, 2026-12-23) Wires `useMemberChangeRefresh` so new membership change events in an open group's
 *   history refresh cached group members in the background even when the group panel is closed.
 * - (#2132, 2026-12-24) An open group that leaves the list stays open until its history answers: leaving the list is
 *   not proof of a removal, and closing it would drop the subscription that brings the answer. While its access is
 *   lost it is read again on a group list notice and when the page is shown, not on a timer. Leaving the list or
 *   coming back to it also reads the history once. Once the list was read, a route that names a group outside it
 *   still opens that group, so going back to it, also from another page, shows what its history answers instead of
 *   loading for good. Its title is known only while the page that last saw it listed is open.
 */
import { useCallback, useEffect, useMemo, useRef, useSyncExternalStore } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import type { AvatarSubject } from '../../../../components/avatar';
import { useNotifyUnavailable } from '../../../../components/notifications';
import type { GuiRoute, ObjectPanelSubject } from '../../../../state/routes';
import type { NoticeAction } from '../../../../state/types';
import { messageRecheck } from '../message/recheck-message';
import { avatarKey, useAvatar, type AvatarKey, type AvatarPorts } from '../../../avatar';
import {
  CONNECTED_CHAT_RECOVERY_PENDING_NOTICE,
  directNames,
  directReadonlyReason,
  EMPTY_GROUP_CHAT_SNAPSHOT,
  EMPTY_GROUP_SEND_SNAPSHOT,
  GROUP_POST_UNKNOWN_NOTICE,
  historyNotice,
  isCanonicalAgentUri,
  mergeGroupDisplayedMessages,
  useGroupChat,
  useHistorySubscription,
  type ConnectedChatController,
  type ConnectedChatPort,
  type ConnectedChatSnapshot,
  type GroupChatPort,
  type GroupSendPort,
} from '../../../chat-channels';
import { mentionCandidates, mentionsStillInDraft, type MentionCandidatesModel } from '../composer/mention-model';
import {
  chatViewModel,
  type ChatActions,
  type ChatHistoryInput,
  type ChatModelInput,
  type ChatSubjectModel,
  type ChatViewModel,
} from '../chat-view-model';
import { chatRouteKey, routeForTarget, selectionForRoute, type ChatRouteRef, type ChatSelection } from './route-bridge';
import { isCanonicalUserUri, userAddress } from '../../../../lib/user-address';
import { usePeopleNames } from '../new/use-conversation-people';
import type { ConversationPorts, RecapPorts } from '../ports';
import { currentGroupSender, groupSender, useSharedConnectedChat } from './shared-connected-chat';
import { invalidateMembershipRead } from '../departure/progress';
import { useSharedGroupAdmin } from './shared-group-admin';
import { prepareAssistantDraft } from '../../../agents';
import { usePageAvailable } from '../../../../app/page-availability';
import { usePublication } from '../publication/use-publication';
import { useRecapController } from './use-recap-controller';
import { useGroupTabs } from './group-tabs';
import { useReadMarker } from './use-read-marker';
import { useVerifiedContact } from '../assistant/use-verified-contact';
import { useMemberDirectory, useTargetConversation } from './use-target-conversation';
import { useWaitingMembers } from '../members/use-waiting-members';
import type { WaitingAgent } from '../../../agents';
import { useMemberChangeRefresh } from '../members/use-member-change-refresh';
import { useMainAgentChat, type MainAgentChat } from '../main-agent/use-main-agent-chat';

type Reporter = NonNullable<ConnectedChatPort['reportUnavailable']>;

export interface ChatControllerInput {
  readonly draftOrg?: string | null;
  readonly capabilities: GuiCapabilities;
  readonly route: ChatRouteRef & { readonly focusMessageId?: string; readonly orgId?: string };
  readonly navigate: (route: GuiRoute) => void;
  readonly openPanel?: (subject: ObjectPanelSubject) => void;
  readonly avatar?: AvatarPorts;
  readonly recap?: RecapPorts;
  readonly readPorts?: Pick<ConversationPorts, 'markRead' | 'unread' | 'people'>;
  readonly findConversation?: ConversationPorts['find'];
  readonly toast?: (message: string, action?: NoticeAction) => void;
}

interface ProjectionInput extends ChatControllerInput {
  readonly controller: ConnectedChatController | null;
  readonly reportUnavailable: Reporter;
}

export interface ChatController {
  readonly model: ChatViewModel;
  readonly actions: ChatActions;
  readonly mainAgent?: MainAgentChat;
  readonly waiting?: readonly WaitingAgent[];
}

const NO_CHAT: ConnectedChatSnapshot = {
  status: 'ready', targets: [], sessions: [], groups: [], groupsUnknown: false, conversationTargetIds: [],
  activeTargetId: null, recoveryPending: false, conversationsUnknown: false, drafts: {}, recapDrafts: {}, entries: {},
};

const noSubscription = () => () => {};

interface SubjectSeed {
  readonly subject: Omit<ChatSubjectModel, 'avatar'>;
  readonly key: AvatarKey;
  readonly avatarKind: 'agent' | 'person' | 'group';
}

function userKey(id: string): AvatarKey {
  return avatarKey({ kind: 'user', owner: id.startsWith('user:') ? id.slice('user:'.length) : id });
}

function directSeed(snapshot: ConnectedChatSnapshot, targetId: string, names: ReadonlyMap<string, string>): SubjectSeed {
  const target = snapshot.targets.find(row => row.id === targetId);
  const { title, named } = directNames([...snapshot.sessions.map(head => head.peer), targetId],
    snapshot.targets, snapshot.listing, names).get(targetId)!;
  const address = named ? undefined : targetId;
  const entry = snapshot.entries[targetId];
  const document = entry?.documentId ?? entry?.conversationId ?? targetId;
  const agentId = target?.agentId ?? null;
  if (target?.kind === 'agent' || (!target && targetId.startsWith('agent:'))) {
    return {
      subject: { kind: 'direct', id: document, title, address, panel: agentId ? { kind: 'agent', agentId } : null },
      key: avatarKey({ kind: 'agent', agentId: agentId ?? targetId }),
      avatarKind: 'agent',
    };
  }
  return { subject: { kind: 'direct', id: document, title, address, panel: null }, key: userKey(targetId), avatarKind: 'person' };
}

function avatarOf(seed: SubjectSeed | null, resolved: ReturnType<typeof useAvatar>): AvatarSubject {
  const name = seed?.subject.title ?? '';
  if (seed?.avatarKind === 'group') return { kind: 'group', name, image: resolved.image, members: [] };
  return { kind: seed?.avatarKind ?? 'agent', name, image: resolved.image, look: resolved.look };
}

/** The chat view's model and actions for the conversation the route names, on the connection's shared controller. */
export function useChatController(input: ChatControllerInput): ChatController {
  const notifyUnavailable = useNotifyUnavailable();
  const reporter = useRef(notifyUnavailable);
  reporter.current = notifyUnavailable;
  const reportUnavailable = useCallback<Reporter>((subject, detail) => reporter.current(subject, detail), []);
  const navigate = useCallback((next: GuiRoute) => {
    const orgId = input.route.orgId;
    if (orgId !== undefined && (next.page === 'chat' || next.page === 'feed') && next.orgId === undefined) {
      input.navigate({ ...next, orgId });
    } else {
      input.navigate(next);
    }
  }, [input.navigate, input.route.orgId]);
  const controller = useSharedConnectedChat(input.capabilities, reportUnavailable);
  const chat = useChatProjection({ ...input, navigate, controller, reportUnavailable });
  const routeTarget = input.route.conversationId ? undefined : input.route.targetUri;
  const waiting = useWaitingMembers(chat.model, { capabilities: input.capabilities, controller, routeTarget, report: reportUnavailable });
  return useMainAgentChat({ ...chat, waiting }, {
    capabilities: input.capabilities, controller, navigate, routeTarget, openPanel: input.openPanel,
  });
}

function useChatProjection({
  capabilities, controller, route, navigate, openPanel, avatar, recap, readPorts, findConversation, toast, draftOrg,
  reportUnavailable,
}: ProjectionInput): ChatController {
  const state = useSyncExternalStore(controller?.subscribe ?? noSubscription, controller?.getSnapshot ?? (() => NO_CHAT));
  const identity = capabilities.chatSession?.actor;
  const trusted = typeof identity === 'string' && identity.length > 0;
  const refreshDirectory = useCallback(async () => { await controller?.refreshDirectory(); }, [controller]);
  useEffect(() => {
    if (capabilities.groupChatRead && controller?.getSnapshot().status === 'ready') {
      void controller.refreshDirectory(route.conversationId);
    }
  }, [controller, capabilities.groupChatRead, route.conversationId, route.targetUri, route.draftId, route.orgId]);

  const participant = identity?.startsWith('u.') ? state.participant ?? userAddress(identity) : identity;
  const groupPort = useMemo<GroupChatPort | undefined>(() => (
    capabilities.groupChatRead && controller
      ? {
        read: capabilities.groupChatRead, refreshDirectory, reportUnavailable, identity: participant,
        onRemoved: (id, related) => {
          invalidateMembershipRead(capabilities);
          if (capabilities.chatDrafts) capabilities.chatDrafts.store.discardGroup(id, related);
          else related.forEach(key => currentGroupSender(capabilities)?.discardDraft(key));
        },
      }
      : undefined
  ), [capabilities, controller, refreshDirectory, reportUnavailable, participant]);
  const groupController = useGroupChat(groupPort, state.groups, state.targets);
  const groupState = useSyncExternalStore(
    groupController?.subscribe ?? noSubscription,
    groupController?.getSnapshot ?? (() => EMPTY_GROUP_CHAT_SNAPSHOT),
  );
  const groupChat = useRef(groupController);
  groupChat.current = groupController;
  const groupSendPort = useMemo<GroupSendPort | undefined>(() => (
    capabilities.groupPost ? {
      post: capabilities.groupPost,
      draftStore: capabilities.chatDrafts?.store,
      reportUnavailable,
      identity: participant,
      resolveMemberName: (groupId, memberId) => groupChat.current?.resolveMemberName(groupId, memberId) ?? memberId,
    } : undefined
  ), [capabilities.groupPost, capabilities.chatDrafts, reportUnavailable, participant]);
  const groupSend = groupSender(capabilities, groupSendPort);
  const groupSendState = useSyncExternalStore(
    groupSend?.subscribe ?? noSubscription,
    groupSend?.getSnapshot ?? (() => EMPTY_GROUP_SEND_SNAPSHOT),
  );
  const { controller: groupAdmin, snapshot: groupAdminState } = useSharedGroupAdmin(capabilities.groupAdmin, reportUnavailable);

  const target = route.conversationId ? undefined : route.targetUri;
  const member = target?.startsWith('user:') ? target : undefined;
  const listed = route.conversationId
    ? state.sessions.find(row => row.documentId === route.conversationId || row.conversationId === route.conversationId)?.peer
    : undefined;
  const fallback = !capabilities.chatTargets && capabilities.chatSend && state.status === 'ready'
    ? member ?? (listed?.startsWith('user:') ? listed : undefined) : undefined;
  const verified = useVerifiedContact(controller, fallback, route.orgId, capabilities.chatSession?.generation);
  const servedMembers = useMemberDirectory(controller, capabilities.chatTargets ? member : undefined, route.orgId);
  const memberDirectory = fallback ? verified : servedMembers;
  const agent = target && isCanonicalAgentUri(target) ? target : undefined;
  const draftId = agent && route.draftId && controller?.tabDrafts.ids(agent).includes(route.draftId) ? route.draftId : undefined;
  const listedDraft = agent && route.draftId
    ? state.sessions.find(row => row.peer === agent && row.conversationId === route.draftId) : undefined;
  const expiredDraft = Boolean(route.draftId && !draftId && !listedDraft && state.status === 'ready');
  const { resolution, retry: retryFind } = useTargetConversation(member || route.draftId ? undefined : findConversation, target, reportUnavailable);
  const foundId = listedDraft?.documentId ?? (resolution.kind === 'found' ? resolution.id : undefined);
  const startNew = Boolean(draftId) || resolution.kind === 'new';
  const recipient = startNew ? state.targets.find(row => row.id === target || row.agentId === target)?.id : undefined;
  const ref = useMemo<ChatRouteRef>(() => ({ conversationId: route.conversationId ?? foundId, draftId,
    targetUri: foundId ? undefined : recipient ?? route.targetUri }),
    [route.conversationId, foundId, route.targetUri, recipient, draftId]);
  const recentMember = capabilities.chatTargets && !capabilities.hostLink && isCanonicalUserUri(listed)
    ? listed : undefined;
  const checkTarget = recentMember ?? (draftId ? undefined : agent);
  const attempted = useRef<string | null>(null);
  useEffect(() => {
    if (!checkTarget) {
      attempted.current = null;
      return;
    }
    if (!controller || state.status !== 'ready' || attempted.current === checkTarget || state.targetRefresh?.status === 'loading') return;
    attempted.current = checkTarget;
    if (!state.targets.some(row => row.id === checkTarget)) void controller.refreshTargets();
  }, [controller, checkTarget, state.status, state.targetRefresh, state.targets]);
  const listRead = state.status === 'ready' && !state.groupsUnknown;
  const routedGroupId = route.conversationId && (groupState.entries[route.conversationId]
    || (groupController && listRead && route.conversationId.startsWith('g.'))) ? route.conversationId : null;
  const groupIds = useMemo(() => {
    const listed = state.groups.map(group => group.conversationId);
    return routedGroupId && !listed.includes(routedGroupId) ? [...listed, routedGroupId] : listed;
  }, [state.groups, routedGroupId]);
  const targetIds = useMemo(() => verified.row ? [verified.row.uri] : state.targets
    .filter(row => !member || (row.kind === 'human' && (!route.orgId || row.orgs?.includes(route.orgId))))
    .map(row => row.id), [state.targets, member, route.orgId, verified.row]);
  const selection: ChatSelection = useMemo(() => (
    memberDirectory.pending || expiredDraft || resolution.kind === 'loading' || resolution.kind === 'error' || (startNew && !recipient)
      ? { kind: 'unresolved' }
      : selectionForRoute(ref, { targetIds, sessions: state.sessions, groupIds })
  ), [memberDirectory.pending, expiredDraft, resolution.kind, startNew, recipient, ref, targetIds, state.sessions, groupIds]);
  const activeGroupId = groupState.activeGroupId;
  const activeTargetId = state.activeTargetId;
  const activeEntry = activeTargetId ? state.entries[activeTargetId] : undefined;
  const appliedRoute = useRef<string | null>(null);
  const leavingRoute = useRef<string | null>(null);

  useEffect(() => {
    appliedRoute.current = null;
    leavingRoute.current = null;
  }, [controller, groupController]);
  useEffect(() => () => controller?.close(), [controller]);

  useEffect(() => {
    if (!controller || state.status !== 'ready') return;
    const key = chatRouteKey(ref);
    if (appliedRoute.current === key) {
      leavingRoute.current = null;
      return;
    }
    if (leavingRoute.current === key) return;
    leavingRoute.current = null;
    if (selection.kind === 'unresolved') return;
    const peer = selection.kind === 'session' ? selection.peer : selection.kind === 'target' ? selection.targetId : null;
    if (peer && state.entries[peer]?.operation?.status === 'in-flight') return;
    appliedRoute.current = key;
    if (selection.kind === 'none') {
      controller.deselect();
      groupController?.deselect();
    } else if (selection.kind === 'group') {
      if (activeGroupId !== selection.groupId) {
        controller.deselect();
        void groupController?.select(selection.groupId);
      }
    } else if (selection.kind === 'session') {
      groupController?.deselect();
      if (activeTargetId !== selection.peer || activeEntry?.conversationId !== selection.legacyId) {
        controller.selectConversation(selection.peer, selection.legacyId);
      }
    } else {
      groupController?.deselect();
      if (draftId && activeTargetId === selection.targetId && activeEntry?.conversationId === draftId) return;
      if (startNew || activeTargetId !== selection.targetId || controller.tabDrafts.ids(selection.targetId).includes(activeEntry?.conversationId ?? '')) {
        controller.select(selection.targetId, startNew ? 'new' : undefined, draftId);
      }
    }
  }, [controller, groupController, state.status, ref, selection, activeGroupId, activeTargetId, activeEntry?.conversationId, startNew, draftId, state.entries]);

  const redirected = useRef<string | null>(null);
  useEffect(() => {
    if (!foundId || !target) {
      redirected.current = null;
      return;
    }
    if (state.status !== 'ready' || selection.kind !== 'session') return;
    if (redirected.current === foundId) return;
    redirected.current = foundId;
    navigate({ page: 'chat', conversationId: foundId, ...(route.focusMessageId ? { focusMessageId: route.focusMessageId } : {}) });
  }, [foundId, navigate, route.focusMessageId, selection.kind, state.status, target]);

  useEffect(() => {
    if (state.status !== 'ready' || !activeTargetId || activeGroupId) return;
    if (selection.kind !== 'target' || selection.targetId !== activeTargetId) return;
    const entryForRoute = controller?.getSnapshot().entries[activeTargetId];
    const next = routeForTarget(activeTargetId, entryForRoute, state.sessions);
    if (!next.conversationId || appliedRoute.current === chatRouteKey(next)) return;
    leavingRoute.current = chatRouteKey(ref);
    appliedRoute.current = chatRouteKey(next);
    navigate(next);
  }, [controller, state.status, state.sessions, selection, ref, activeTargetId, activeGroupId, activeEntry, navigate]);

  const groupSelected = selection.kind === 'group' && activeGroupId === selection.groupId ? selection.groupId : null;
  useEffect(() => {
    if (groupSelected && !state.groupsUnknown) groupSend?.restore(groupSelected);
  }, [groupSelected, groupSend, state.groups, state.groupsUnknown]);
  const directSelected = !groupSelected && activeTargetId && !activeGroupId
    && ((selection.kind === 'session' && selection.peer === activeTargetId && selection.legacyId === activeEntry?.conversationId)
      || (selection.kind === 'target' && selection.targetId === activeTargetId
        && (!draftId || activeEntry?.conversationId === draftId)
        && (!startNew || appliedRoute.current === chatRouteKey(ref))))
    ? activeTargetId : null;
  const groupTabs = useGroupTabs(capabilities, groupSelected, navigate, refreshDirectory);
  const listedHead = groupSelected ? state.groups.find(group => group.conversationId === groupSelected) : undefined;
  const openedHeads = useRef(new Map<string, NonNullable<typeof listedHead>>());
  if (listedHead) openedHeads.current.set(listedHead.conversationId, listedHead);
  const groupHead = listedHead ?? (groupSelected ? openedHeads.current.get(groupSelected) : undefined);
  const peopleNames = usePeopleNames(readPorts?.people, state);
  const verifiedName = verified.row?.displayName;
  const knownNames = useMemo(() => directSelected && verifiedName
    ? new Map([...peopleNames, [directSelected, verifiedName]]) : peopleNames, [peopleNames, directSelected, verifiedName]);
  const seed: SubjectSeed | null = groupSelected
    ? {
      subject: { kind: 'group', id: groupSelected, title: groupHead?.title ?? '群聊',
        panel: { kind: 'group', conversationId: groupSelected } },
      key: avatarKey({ kind: 'group', conversationId: groupSelected }),
      avatarKind: 'group',
    }
    : directSelected ? directSeed(state, directSelected, knownNames) : null;
  const resolvedAvatar = useAvatar(avatar, seed?.key ?? 'org:none');
  const subject: ChatSubjectModel | null = seed ? { ...seed.subject, avatar: avatarOf(seed, resolvedAvatar) } : null;

  const groupEntry = groupSelected ? groupState.entries[groupSelected] : undefined;
  const directEntry = directSelected ? state.entries[directSelected] : undefined;
  const activeGroupReader = groupSelected && !groupEntry?.membershipStatus ? groupController : null;
  const activeDirectReader = directSelected && !directEntry?.historyRevoked ? controller : null;
  const activeHistoryReader = activeGroupReader ?? activeDirectReader;
  const historyDocumentId = activeGroupReader ? groupSelected : activeDirectReader ? directEntry?.documentId ?? null : null;
  const historyApi = activeGroupReader ? capabilities.groupChatRead : capabilities.messageRead;
  const historyInterrupted = useHistorySubscription(
    activeHistoryReader, historyDocumentId, capabilities.watchHistory,
    activeDirectReader && directEntry && !directEntry.conversationId ? directSelected : null,
  );
  const groupDetail = groupSelected ? groupAdminState.groups[groupSelected]?.detail : undefined;
  const groupMembers = groupDetail?.members;
  useEffect(() => {
    if (!groupSelected || !groupMembers) return;
    groupController?.setMembers(groupSelected, groupMembers);
    groupSend?.pruneMentions(groupSelected, new Set(groupMembers.filter(member => member.memberId !== participant)
      .map(member => member.memberId)));
  }, [groupController, groupMembers, groupSelected, groupSend, participant]);
  useEffect(() => {
    if (!groupSend || !groupSelected || groupEntry?.historyStatus !== 'ready') return;
    groupSend.reconcileMessages(groupSelected, groupEntry.messages);
  }, [groupSend, groupSelected, groupEntry?.historyStatus, groupEntry?.messages, groupSendState.sentMessages]);
  const lostMembership = activeGroupId && (groupState.entries[activeGroupId]?.membershipStatus
    || (!state.groupsUnknown && !state.groups.some(group => group.conversationId === activeGroupId))) ? activeGroupId : null;
  useEffect(() => {
    if (lostMembership) groupSend?.clearTransient(lostMembership);
  }, [groupSend, lostMembership]);
  const groupMessages = groupSelected && !groupEntry?.membershipStatus
    ? mergeGroupDisplayedMessages(groupEntry?.messages ?? [], groupSendState.sentMessages[groupSelected])
    : [];
  const pending = groupSelected && !groupEntry?.membershipStatus
    ? groupSendState.pendingMessages[groupSelected] : directEntry?.pendingMessage;
  const hasRecapBlock = groupMessages.some(message => message.blockKind === 'recap');
  useEffect(() => {
    if (!groupSelected || (!hasRecapBlock && !recap?.setPublished) || !groupAdmin) return;
    void groupAdmin.ensureMembersLoaded(groupSelected);
  }, [groupSelected, hasRecapBlock, groupAdmin, recap?.setPublished]);
  useEffect(() => {
    if (!groupController) return undefined;
    const recheck = () => { if (document.visibilityState !== 'hidden') void groupController.recheckAccess(); };
    document.addEventListener('visibilitychange', recheck);
    const stop = capabilities.watchGroupList?.(recheck);
    return () => {
      document.removeEventListener('visibilitychange', recheck);
      stop?.();
    };
  }, [groupController, capabilities.watchGroupList]);
  const groupListed = state.groupsUnknown ? null : Boolean(listedHead);
  const lastListed = useRef<{ readonly id: string | null; readonly listed: boolean }>({ id: null, listed: false });
  useEffect(() => {
    if (groupListed === null) return;
    const before = lastListed.current;
    lastListed.current = { id: groupSelected, listed: groupListed };
    if (!groupSelected || before.id !== groupSelected || before.listed === groupListed) return;
    void (groupListed ? groupController?.recheckAccess() : groupController?.reconcile());
  }, [groupController, groupSelected, groupListed]);
  useMemberChangeRefresh({
    groupId: groupSelected,
    historyStatus: groupEntry?.historyStatus,
    membershipStatus: groupEntry?.membershipStatus,
    messages: groupEntry?.messages,
    groupAdmin,
    watchGroupList: capabilities.watchGroupList,
  });

  const confirmed = directEntry?.historyStatus !== 'new' && typeof directEntry?.conversationId === 'string' && directEntry.conversationId.length > 0;
  const unaddressable = capabilities.chatTargets !== undefined && directSelected && state.status === 'ready'
    ? directReadonlyReason(directSelected, state.targets, state.listing, capabilities.hostLink !== undefined)
    : null;
  const sendable = !directEntry?.historyRevoked && capabilities.chatSend !== undefined && trusted && unaddressable === null
    && (capabilities.chatTargets !== undefined
      || Boolean(verified.row && verified.row.uri === directSelected)
      || (selection.kind === 'session' && confirmed && isCanonicalAgentUri(selection.peer)));
  const groupSendable = capabilities.groupPost !== undefined && trusted && groupSend !== null;
  const draftStore = capabilities.chatDrafts?.store;
  const draftAddress = groupSelected ? ['group', groupSelected] as const
    : directSelected && confirmed ? ['direct', directSelected, directEntry.conversationId!] as const : null;
  const draftVerified = useSyncExternalStore(
    draftStore?.verifyOnResume ? draftStore.watchVerification : noSubscription,
    () => !draftStore?.verifyOnResume || (draftStore.identified && (!draftAddress
      || !!(draftOrg && historyDocumentId && !state.groupsUnknown && draftStore.verified(draftAddress, draftOrg, historyDocumentId)))),
  );
  useEffect(() => {
    if (!draftStore?.verifyOnResume || !draftOrg || !historyDocumentId || state.groupsUnknown) return;
    if (groupSelected && groupSendable && groupEntry?.historyStatus === 'ready' && !groupEntry.stale) {
      const address = ['group', groupSelected] as const;
      const membership = groupTabs.membership;
      if (membership && membership.self === draftStore.localOwner) {
        draftStore.linkGroup(groupSelected, membership.groupId, membership.local);
      }
      draftStore.confirmConversation(address, draftOrg, historyDocumentId);
      const current = groupSend?.getSnapshot();
      draftStore.keepEdit(address, current?.drafts[groupSelected], current?.recapDrafts[groupSelected]);
      groupSend?.restore(groupSelected);
    } else if (directSelected && sendable && directEntry?.conversationId && directEntry.historyStatus === 'ready') {
      const address = ['direct', directSelected, directEntry.conversationId] as const;
      draftStore.confirmConversation(address, draftOrg, historyDocumentId);
      draftStore.keepEdit(address, state.drafts[directSelected], state.recapDrafts[directSelected]);
      const saved = draftStore.read(address);
      if (!saved || state.drafts[directSelected] || state.recapDrafts[directSelected]) return;
      controller?.setDraft(directSelected, saved.text);
      if (saved.recap) controller?.setRecapDraft(directSelected, saved.recap);
    }
  }, [draftStore, draftVerified, draftOrg, historyDocumentId, state.groupsUnknown, groupSelected, groupSendable, groupEntry,
    groupSend, groupTabs.membership, directSelected, sendable, directEntry, state.drafts, state.recapDrafts, controller]);
  const groupOperation = groupSelected ? groupSendState.operations[groupSelected] : undefined;
  const unknownGroupOperation = groupOperation?.status === 'unknown' ? groupOperation.requestId : undefined;
  useEffect(() => {
    if (unknownGroupOperation !== undefined) void activeGroupReader?.refresh();
  }, [activeGroupReader, groupSelected, unknownGroupOperation]);
  const conversationId = groupEntry?.membershipStatus || directEntry?.historyRevoked
    ? null : groupSelected ?? (confirmed ? subject?.id ?? null : null);
  const entry = groupEntry ?? directEntry;
  const refreshActiveHistory = useCallback(async () => {
    if (groupSelected) await groupController?.refresh();
    else if (directSelected) await controller?.refresh();
  }, [controller, directSelected, groupController, groupSelected]);
  const rereadGroup = useCallback((origin: string) => {
    if (!activeGroupReader) return;
    const { activeGroupId, entries } = activeGroupReader.getSnapshot();
    if (activeGroupId !== origin || !entries[origin] || entries[origin].membershipStatus) return;
    return activeGroupReader.reconcile();
  }, [activeGroupReader]);
  const recaps = useRecapController({
    ports: recap,
    conversationId,
    identity: participant,
    generation: capabilities.chatSession?.generation,
    rereadGroup,
    toast,
    report: reportUnavailable,
    viewBlock: (blockId) => {
      if (conversationId) navigate({ page: 'feed', block: { conversationId, blockId } });
    },
    onMutated: refreshActiveHistory,
  });
  const selfGroupMember = groupMembers?.find(member => member.memberId === (groupDetail?.self ?? participant));
  const isGroupOwner = groupDetail?.canManageMembers === true
    || (Boolean(participant) && groupDetail?.createdBy === participant);
  const canPublishRecap = groupSelected !== null
    ? (selfGroupMember ? (selfGroupMember.canPublish ?? (selfGroupMember.manager || isGroupOwner)) : false)
    : directSelected !== null && trusted;
  const isOwner = groupSelected !== null ? isGroupOwner : directSelected !== null && trusted;
  const resolveRecapName = useCallback(
    (principalId: string) => (groupSelected
      ? groupController?.resolveMemberName(groupSelected, principalId) ?? principalId
      : state.targets.find(row => row.agentId === principalId)?.displayName
        ?? directNames([principalId], state.targets, state.listing, knownNames).get(principalId)!.title),
    [groupController, groupSelected, state.targets, state.listing, knownNames],
  );
  const latest = entry?.historyStatus === 'ready' && !groupEntry?.stale
    ? entry.messages.filter(row => row.author !== 'system' && !row.membershipEvent && row.delivery === undefined).at(-1)?.id
    : undefined;
  const onLatestVisible = useReadMarker(readPorts, conversationId, latest, reportUnavailable);

  let history: ChatHistoryInput | undefined;
  let input: Omit<ChatModelInput, 'subject' | 'now'> = {};
  const selectedMentions = groupSelected
    ? (groupSendState.mentions[groupSelected] ?? []).map(id => ({
      id, label: groupController?.resolveMemberName(groupSelected, id) ?? id,
    }))
    : [];
  if (groupSelected) {
    const membership = groupEntry?.membershipStatus ?? 'member';
    const members = groupAdminState.groups[groupSelected];
    const candidates: MentionCandidatesModel | null = groupAdmin
      ? {
        status: members?.status ?? 'loading',
        items: members?.detail
          ? mentionCandidates(members.detail.members, members.detail.self ?? participant)
            .map(candidate => ({ ...candidate, name: groupController?.resolveMemberName(groupSelected, candidate.id) ?? candidate.name }))
          : [],
        ...(members?.status === 'error' ? { error: members.message } : {}),
      }
      : null;
    const replyTarget = groupSendState.replyTargets[groupSelected];
    const repliesToRecap = replyTarget !== undefined
      && groupMessages.some(message => message.blockKind === 'recap' && message.id === replyTarget.messageId);
    history = {
      status: groupEntry?.historyStatus ?? 'loading',
      error: groupEntry?.historyError,
      stale: groupEntry?.stale,
      messages: pending ? [...groupMessages, pending] : groupMessages,
      canLoadOlder: Boolean(groupEntry?.nextCursor),
      loadingOlder: groupEntry?.loadingMore === true,
      notice: groupEntry ? historyNotice(groupEntry) : undefined,
    };
    input = {
      history,
      membership,
      composer: groupSendable ? 'ready' : 'readonly',
      draft: groupSendState.drafts[groupSelected] ?? '',
      recapDraft: groupSendState.recapDrafts[groupSelected],
      operation: groupOperation
        ? { status: groupOperation.status, error: groupOperation.status === 'unknown'
          ? GROUP_POST_UNKNOWN_NOTICE : groupOperation.error }
        : undefined,
      mentions: selectedMentions,
      mentionCandidates: candidates,
      quote: replyTarget ? { ...replyTarget, ...(repliesToRecap ? { authorName: `${subject?.title} · Recap` } : {}) } : null,
    };
  } else if (directSelected) {
    history = !confirmed || !directEntry
      ? { status: !startNew && state.conversationsUnknown ? 'unread' : sendable ? 'new' : 'unconfirmed', messages: pending ? [pending] : [] }
      : {
        status: directEntry.historyStatus,
        error: directEntry.historyError,
        stale: directEntry.historyStatus === 'ready' && directEntry.historyError !== undefined,
        messages: pending ? [...directEntry.messages, pending] : directEntry.messages,
        canLoadOlder: Boolean(directEntry.nextCursor),
        loadingOlder: directEntry.loadingMore === true,
        notice: historyNotice(directEntry),
      };
    input = {
      history,
      composer: sendable ? 'ready' : 'readonly',
      readonlyReason: unaddressable,
      draft: state.drafts[directSelected] ?? '',
      recapDraft: state.recapDrafts[directSelected],
      operation: state.recoveryPending ? undefined : directEntry?.operation,
    };
  }

  const opening = !subject && selection.kind !== 'none';
  const directoryFailed = state.status === 'error';
  const targetMissing = state.status === 'ready' && selection.kind === 'unresolved'
    && target && (resolution.kind === 'legacy' || startNew);
  const missingReason = !targetMissing || memberDirectory.pending || state.targetRefresh?.status === 'loading' ? null
    : verified.error ? verified.error
    : state.targetRefresh?.status === 'error' ? state.targetRefresh.error
    : target.startsWith('user:') ? '当前无法给这位成员发私信。' : '没有找到可对话的对象。';
  const duplicateFailure = directEntry?.operation?.status === 'definitive-failure'
    && directEntry.notice === directEntry.operation.error;
  const model = chatViewModel({
    ...input,
    subject,
    now: Date.now(),
    opening,
    openError: !opening ? null
      : expiredDraft ? '这份对话草稿已失效，请从对象重新打开。'
      : directoryFailed ? state.error ?? '对话目录暂时读不到。'
      : resolution.kind === 'error' ? '对话查找失败。'
      : state.status === 'ready' && selection.kind === 'unresolved' && foundId ? '这个对话尚未出现在目录中。'
      : missingReason,
    historyInterrupted,
    notice: !controller
      ? '当前连接不能读取对话。'
      : ([state.recoveryPending ? null : (duplicateFailure ? state.notice : directEntry?.notice ?? state.notice),
        opening ? undefined : verified.error, state.directoryNotice,
        capabilities.chatDrafts?.store.notice].filter(Boolean).join(' ') || null),
    recovery: state.recoveryPending
      ? { notice: activeEntry?.operation?.error ?? state.notice ?? CONNECTED_CHAT_RECOVERY_PENDING_NOTICE }
      : null,
    focusMessageId: route.focusMessageId ?? null,
    selfId: participant,
    canPublishRecap,
    isOwner,
    resolveName: resolveRecapName,
    recapOverlays: recaps.overlays,
  });
  const groupComposing = groupSelected !== null && groupSend !== null && model.composer.capability === 'ready';

  const publication = usePublication({
    group: groupComposing && groupSendable && !groupEntry?.membershipStatus ? groupSelected : null,
    title: subject?.title ?? '当前群聊', author: participant,
    name: selfGroupMember?.displayName || '我', allowed: canPublishRecap && !groupEntry?.stale,
    scope: capabilities, store: capabilities.chatDrafts?.store, messages: groupMessages,
    post: capabilities.groupPost, read: capabilities.groupChatRead, publish: recap?.setPublished,
    refresh: refreshActiveHistory,
  });

  const panel = subject?.panel ?? null;
  const createShown = usePageAvailable('agent-create');
  const contactsShown = usePageAvailable('contacts');
  const groupAvailable = usePageAvailable('group-new');
  const client = capabilities.client;
  const blocked = groupSelected ? groupTabs.busy : state.recoveryPending || directEntry?.operation?.status === 'in-flight';
  const sessions = state.sessions.filter(row => row.peer === directSelected).reverse();
  const drafts = directSelected ? controller?.tabDrafts.ids(directSelected) ?? [] : [];
  const items: { id: string; label: string; title?: string }[] = subject && directSelected && subject.avatar.kind === 'agent' ? [
    ...sessions.map((head, i) => ({ id: head.documentId, label: `${subject.title} · 对话 ${i + 1}` })),
    ...drafts.map((id, i) => ({ id, label: `${subject.title} · 新对话${drafts.length > 1 ? ' ' + (i + 1) : ''}` })),
  ] : [];
  const activeId = subject?.avatar.kind === 'agent'
    ? sessions.find(row => row.conversationId === directEntry?.conversationId)?.documentId ?? draftId : undefined;
  if (draftId && subject && directSelected && !sessions.length) {
    items.unshift({ id: directSelected, label: `${subject.title} · 默认对话` });
  }
  if (groupSelected && subject && groupTabs.onSelect) {
    const groupTitle = groupTabs.items?.[0]?.title ?? subject.title;
    for (const row of groupTabs.items ?? []) {
      items.push({ id: row.conversationId, title: row.title, label: `${groupTitle} · ${row.title}` });
    }
  }
  if (subject && !activeId && !items.some(item => item.id === subject.id)) {
    const label = groupSelected ? '群聊' : subject.avatar.kind === 'person' ? '私聊' : '新对话';
    items.push({ id: subject.id, label: `${subject.title} · ${label}` });
  }
  const actions: ChatActions = {
    tabs: subject ? {
      items, selected: activeId ?? subject.id, blocked,
      create: groupSelected && groupSendable ? groupTabs.onCreate : undefined,
      error: groupSelected ? groupTabs.error : undefined,
      retry: groupSelected ? groupTabs.onRefresh : undefined,
      select: (id) => {
        if (groupSelected && !blocked && groupSelected !== id) groupTabs.onSelect?.(id);
        if (blocked || id === activeId || !directSelected) return;
        if (sessions.some(row => row.documentId === id)) navigate({ page: 'chat', conversationId: id });
        else if (drafts.includes(id)) navigate({ page: 'chat', targetUri: directSelected, draftId: id });
        else if (id === directSelected) navigate({ page: 'chat', targetUri: directSelected });
      },
      add: directSelected && controller && sendable && subject.avatar.kind === 'agent'
        && state.targets.some(row => row.id === directSelected)
        ? () => navigate({ page: 'chat', targetUri: directSelected, draftId: controller.tabDrafts.create(directSelected) })
        : undefined,
    } : undefined,
    messageScope: JSON.stringify([identity, capabilities.chatSession?.generation, route.orgId]),
    onRecheck: historyDocumentId && historyApi && activeHistoryReader
      ? messageRecheck(historyApi, historyDocumentId, activeHistoryReader.observeRecheck(historyDocumentId)) : undefined,
    assistantOwner: identity,
    onCreateAssistant: client && trusted ? task => {
      if (!createShown) {
        reportUnavailable('创建助手', {});
        return;
      }
      if (!prepareAssistantDraft(client, task, identity)) toast?.('已有创建草稿，已为你保留。');
      navigate({ page: 'agent-create' });
    } : undefined,
    ...recaps.actions,
    ...publication,
    latestReadableId: latest,
    onLatestVisible,
    onRecapDraftChange: (draft) => {
      if (groupSelected) groupSend?.setRecapDraft(groupSelected, draft);
      else if (directSelected) controller?.setRecapDraft(directSelected, draft);
    },
    onDraftChange: (draft, caret, replaced) => {
      if (groupSelected) {
        groupSend?.setDraft(groupSelected, draft, caret, replaced);
        const kept = new Set(mentionsStillInDraft(draft, selectedMentions));
        selectedMentions.filter(mention => !kept.has(mention.id))
          .forEach(mention => groupSend?.removeMention(groupSelected, mention.id, 'edit'));
      } else if (directSelected) {
        controller?.setDraft(directSelected, draft);
      }
    },
    onSend: !draftVerified ? undefined : groupSelected
      ? (groupSendable && model.composer.capability === 'ready'
        ? (text, options) => { void groupSend?.send(groupSelected, text, options); }
        : undefined)
      : directSelected && sendable && controller
        ? (text, options) => { void controller.send(directSelected, text, options); }
        : undefined,
    onLoadOlder: model.history.canLoadOlder
      ? () => {
        if (groupSelected) void groupController?.loadMore(groupSelected);
        else if (directSelected) void controller?.loadMore(directSelected);
      }
      : undefined,
    onRefreshHistory: historyDocumentId && activeHistoryReader
      ? () => { void activeHistoryReader.refresh(true); }
      : undefined,
    onRetryRead: controller && !expiredDraft
      ? () => {
        if (groupSelected) void groupController?.refresh(true);
        else if (state.status === 'error') void controller.retry();
        else if (resolution.kind === 'error') retryFind();
        else if (foundId && selection.kind === 'unresolved') void controller.refreshDirectory();
        else if (verified.error || (targetMissing && member)) memberDirectory.retry();
        else if (targetMissing) void controller.refreshTargets();
        else void controller.refresh(true);
      }
      : undefined,
    onOpenContacts: contactsShown ? () => navigate({ page: 'contacts' }) : undefined,
    onLookupUnknown: state.recoveryPending && controller ? () => { void controller.recover(); } : undefined,
    onAbandonUnknown: state.recoveryPending && controller ? () => controller.abandon() : undefined,
    onQuote: groupComposing && groupSelected
      ? (messageId) => {
        const message = groupMessages.find(row => row.id === messageId);
        if (!message || !groupSend) return;
        const row = model.items.find(item => item.kind === 'message' && item.id === messageId);
        const text = row?.kind === 'message' && row.recap ? row.text : undefined;
        groupSend.setReplyTarget(groupSelected, text === undefined ? message : { ...message, text, bodyNotRecorded: false });
      }
      : undefined,
    onCancelQuote: groupComposing && groupSelected ? () => groupSend?.clearReplyTarget(groupSelected) : undefined,
    onMentionsNeeded: groupComposing && groupSelected && groupAdmin
      ? () => { void groupAdmin.ensureMembersLoaded(groupSelected); }
      : undefined,
    onMention: groupComposing && groupSelected
      ? (memberId, start) => groupSend?.selectMention(groupSelected, memberId, start)
      : undefined,
    onDismissUnknown: groupSelected && groupOperation?.status === 'unknown'
      ? () => groupSend?.dismissUnknown(groupSelected)
      : undefined,
    onOpenPanel: panel && openPanel ? () => openPanel(panel) : undefined,
    onNewGroup: groupAvailable && groupAdmin && directSelected && subject?.avatar.kind === 'agent'
      ? () => navigate({ page: 'group-new' })
      : undefined,
    onOpenReference: (ref) => navigate({ page: 'feed', shareLink: ref }),
  };
  return { model, actions };
}
