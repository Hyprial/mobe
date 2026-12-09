/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §2.3, §2.6, §2.7, layer A):
 * - One hook feeds the one chat view for direct chats and groups. A direct chat wraps the connection's shared
 *   `ConnectedChatController` (the recent list reads the same one); a group wraps `GroupChatController` and
 *   `GroupSendController`. Controllers keep their lifecycle, receipts, history paging and recovery unchanged; the
 *   hook only selects, projects the snapshots into `ChatViewModel` and maps actions back.
 * - The route names the conversation. The route is applied to the controllers once per change; a target route
 *   moves to the conversation's document id once one is known, and the route it leaves is not re-applied while
 *   that navigation is on its way. A route the directory does not list yet shows loading; a failed directory read
 *   shows its error. The landing route closes the open conversation.
 * - The subject shown is the controller's active conversation only when it matches the route, so a stale
 *   selection never flashes under a new route.
 * - Actions exist only when their port does: no send without the send port and a trusted identity, no older page
 *   without a cursor, no lookup without a recovery key. A group the reader is not in has no send.
 * - Direct-chat recovery stays the controller's: look up by the original key or drop the key; never resend. A
 *   group post with an unknown result keeps its notice until dismissed.
 * - Without the chat ports there is no controller; the view then shows the landing with a notice, never data.
 */
import { useCallback, useEffect, useMemo, useRef, useSyncExternalStore } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import type { AvatarSubject } from '../../../../components/avatar';
import { useNotifyUnavailable } from '../../../../components/notifications';
import type { GuiRoute, ObjectPanelSubject } from '../../../../state/routes';
import { avatarKey, useAvatar, type AvatarKey, type AvatarPorts } from '../../../avatar';
import {
  CONNECTED_CHAT_RECOVERY_PENDING_NOTICE,
  EMPTY_GROUP_CHAT_SNAPSHOT,
  EMPTY_GROUP_SEND_SNAPSHOT,
  GROUP_POST_UNKNOWN_NOTICE,
  historyNotice,
  mergeGroupDisplayedMessages,
  useGroupChat,
  useGroupSend,
  type ConnectedChatController,
  type ConnectedChatPort,
  type ConnectedChatSnapshot,
  type GroupChatPort,
  type GroupSendPort,
} from '../../../chat-channels';
import {
  chatViewModel,
  type ChatActions,
  type ChatHistoryInput,
  type ChatMembership,
  type ChatModelInput,
  type ChatSubjectModel,
  type ChatViewModel,
} from '../chat-view-model';
import { chatRouteKey, routeForTarget, selectionForRoute, type ChatRouteRef, type ChatSelection } from './route-bridge';
import { useSharedConnectedChat } from './shared-connected-chat';

type Reporter = NonNullable<ConnectedChatPort['reportUnavailable']>;

export interface ChatControllerInput {
  readonly capabilities: GuiCapabilities;
  readonly route: ChatRouteRef;
  readonly navigate: (route: GuiRoute) => void;
  readonly openPanel?: (subject: ObjectPanelSubject) => void;
  readonly avatar?: AvatarPorts;
}

interface ProjectionInput extends ChatControllerInput {
  readonly controller: ConnectedChatController | null;
  readonly reportUnavailable: Reporter;
}

export interface ChatController {
  readonly model: ChatViewModel;
  readonly actions: ChatActions;
}

const NO_CHAT: ConnectedChatSnapshot = {
  status: 'ready', targets: [], sessions: [], groups: [], groupsUnknown: false, conversationTargetIds: [],
  activeTargetId: null, recoveryPending: false, conversationsUnknown: false, drafts: {}, entries: {},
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

function directSeed(snapshot: ConnectedChatSnapshot, targetId: string): SubjectSeed {
  const target = snapshot.targets.find(row => row.id === targetId);
  const title = target?.displayName ?? targetId;
  const document = snapshot.entries[targetId]?.documentId
    ?? snapshot.sessions.find(head => head.peer === targetId)?.documentId ?? targetId;
  const agentId = target?.agentId ?? null;
  if (target?.kind === 'agent' || (!target && targetId.startsWith('agent:'))) {
    return {
      subject: { kind: 'direct', id: document, title, panel: agentId ? { kind: 'agent', agentId } : null },
      key: avatarKey({ kind: 'agent', agentId: agentId ?? targetId }),
      avatarKind: 'agent',
    };
  }
  return { subject: { kind: 'direct', id: document, title, panel: null }, key: userKey(targetId), avatarKind: 'person' };
}

function avatarOf(seed: SubjectSeed | null, resolved: ReturnType<typeof useAvatar>): AvatarSubject {
  const name = seed?.subject.title ?? '';
  if (seed?.avatarKind === 'group') return { kind: 'group', name, image: resolved.image, members: [] };
  return { kind: seed?.avatarKind ?? 'agent', name, image: resolved.image, look: resolved.look };
}

function membershipOf(status: 'not-member' | 'not-found' | undefined): ChatMembership {
  if (status === 'not-member') return 'not-member';
  if (status === 'not-found') return 'removed';
  return 'member';
}

/** The chat view's model and actions for the conversation the route names, on the connection's shared controller. */
export function useChatController(input: ChatControllerInput): ChatController {
  const notifyUnavailable = useNotifyUnavailable();
  const reporter = useRef(notifyUnavailable);
  reporter.current = notifyUnavailable;
  const reportUnavailable = useCallback<Reporter>((subject, detail) => reporter.current(subject, detail), []);
  const controller = useSharedConnectedChat(input.capabilities, reportUnavailable);
  return useChatProjection({ ...input, controller, reportUnavailable });
}

function useChatProjection({
  capabilities, controller, route, navigate, openPanel, avatar, reportUnavailable,
}: ProjectionInput): ChatController {
  const state = useSyncExternalStore(controller?.subscribe ?? noSubscription, controller?.getSnapshot ?? (() => NO_CHAT));
  const identity = capabilities.chatSession?.actor;
  const trusted = typeof identity === 'string' && identity.length > 0;
  const refreshDirectory = useCallback(async () => { await controller?.refreshDirectory(); }, [controller]);

  const groupPort = useMemo<GroupChatPort | undefined>(() => (
    capabilities.groupChatRead && controller
      ? { read: capabilities.groupChatRead, refreshDirectory, reportUnavailable, identity }
      : undefined
  ), [capabilities.groupChatRead, controller, refreshDirectory, reportUnavailable, identity]);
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
      reportUnavailable,
      identity,
      resolveMemberName: (groupId, memberId) => groupChat.current?.resolveMemberName(groupId, memberId) ?? memberId,
    } : undefined
  ), [capabilities.groupPost, reportUnavailable, identity]);
  const groupSend = useGroupSend(groupSendPort);
  const groupSendState = useSyncExternalStore(
    groupSend?.subscribe ?? noSubscription,
    groupSend?.getSnapshot ?? (() => EMPTY_GROUP_SEND_SNAPSHOT),
  );

  const ref = useMemo<ChatRouteRef>(() => ({ conversationId: route.conversationId, targetUri: route.targetUri }),
    [route.conversationId, route.targetUri]);
  const groupIds = useMemo(() => state.groups.map(group => group.conversationId), [state.groups]);
  const targetIds = useMemo(() => state.targets.map(target => target.id), [state.targets]);
  const selection: ChatSelection = useMemo(
    () => selectionForRoute(ref, { targetIds, sessions: state.sessions, groupIds }),
    [ref, targetIds, state.sessions, groupIds],
  );
  const activeGroupId = groupState.activeGroupId;
  const activeTargetId = state.activeTargetId;
  const activeEntry = activeTargetId ? state.entries[activeTargetId] : undefined;
  const appliedRoute = useRef<string | null>(null);
  const leavingRoute = useRef<string | null>(null);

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
      if (activeTargetId !== selection.targetId) controller.select(selection.targetId);
    }
  }, [controller, groupController, state.status, ref, selection, activeGroupId, activeTargetId, activeEntry?.conversationId]);

  useEffect(() => {
    if (state.status !== 'ready' || !activeTargetId || activeGroupId) return;
    if (selection.kind !== 'target' || selection.targetId !== activeTargetId) return;
    const next = routeForTarget(activeTargetId, activeEntry, state.sessions);
    if (!next.conversationId || appliedRoute.current === chatRouteKey(next)) return;
    leavingRoute.current = chatRouteKey(ref);
    appliedRoute.current = chatRouteKey(next);
    navigate(next);
  }, [state.status, state.sessions, selection, ref, activeTargetId, activeGroupId, activeEntry, navigate]);

  const groupSelected = selection.kind === 'group' && activeGroupId === selection.groupId ? selection.groupId : null;
  const directSelected = !groupSelected && activeTargetId && !activeGroupId
    && ((selection.kind === 'session' && selection.peer === activeTargetId)
      || (selection.kind === 'target' && selection.targetId === activeTargetId))
    ? activeTargetId : null;
  const groupHead = groupSelected ? state.groups.find(group => group.conversationId === groupSelected) : undefined;
  const seed: SubjectSeed | null = groupSelected
    ? {
      subject: { kind: 'group', id: groupSelected, title: groupHead?.title ?? groupSelected,
        panel: { kind: 'group', conversationId: groupSelected } },
      key: avatarKey({ kind: 'group', conversationId: groupSelected }),
      avatarKind: 'group',
    }
    : directSelected ? directSeed(state, directSelected) : null;
  const resolvedAvatar = useAvatar(avatar, seed?.key ?? 'org:none');
  const subject: ChatSubjectModel | null = seed ? { ...seed.subject, avatar: avatarOf(seed, resolvedAvatar) } : null;

  const groupEntry = groupSelected ? groupState.entries[groupSelected] : undefined;
  useEffect(() => {
    if (!groupSend || !groupSelected || groupEntry?.historyStatus !== 'ready') return;
    groupSend.reconcileMessages(groupSelected, groupEntry.messages);
  }, [groupSend, groupSelected, groupEntry?.historyStatus, groupEntry?.messages]);

  const sendable = capabilities.chatSend !== undefined && trusted;
  const groupSendable = capabilities.groupPost !== undefined && trusted && groupSend !== null;
  const directEntry = directSelected ? state.entries[directSelected] : undefined;
  const confirmed = typeof directEntry?.conversationId === 'string' && directEntry.conversationId.length > 0;
  const groupOperation = groupSelected ? groupSendState.operations[groupSelected] : undefined;

  let history: ChatHistoryInput | undefined;
  let input: Omit<ChatModelInput, 'subject' | 'now'> = {};
  if (groupSelected) {
    const membership = membershipOf(groupEntry?.membershipStatus);
    history = {
      status: groupEntry?.historyStatus ?? 'loading',
      error: groupEntry?.historyError,
      stale: groupEntry?.stale,
      messages: mergeGroupDisplayedMessages(groupEntry?.messages ?? [], groupSendState.sentMessages[groupSelected]),
      canLoadOlder: Boolean(groupEntry?.nextCursor),
      loadingOlder: groupEntry?.loadingMore === true,
      notice: groupEntry ? historyNotice(groupEntry) : undefined,
    };
    input = {
      history,
      membership,
      composer: groupSendable ? 'ready' : 'readonly',
      draft: groupSendState.drafts[groupSelected] ?? '',
      operation: groupOperation
        ? { status: groupOperation.status, error: groupOperation.status === 'unknown'
          ? GROUP_POST_UNKNOWN_NOTICE : groupOperation.error }
        : undefined,
    };
  } else if (directSelected) {
    history = !confirmed || !directEntry
      ? { status: state.conversationsUnknown ? 'unread' : sendable ? 'new' : 'unconfirmed', messages: [] }
      : {
        status: directEntry.historyStatus,
        error: directEntry.historyError,
        messages: directEntry.messages,
        canLoadOlder: Boolean(directEntry.nextCursor),
        loadingOlder: directEntry.loadingMore === true,
        notice: historyNotice(directEntry),
      };
    input = {
      history,
      composer: sendable ? 'ready' : 'readonly',
      draft: state.drafts[directSelected] ?? '',
      operation: state.recoveryPending ? undefined : directEntry?.operation,
    };
  }

  const opening = !subject && selection.kind !== 'none';
  const directoryFailed = state.status === 'error';
  const model = chatViewModel({
    ...input,
    subject,
    now: Date.now(),
    opening,
    openError: opening && directoryFailed ? state.error ?? '对话目录暂时读不到。' : null,
    notice: !controller
      ? '当前连接不能读取对话。'
      : state.recoveryPending ? null : (directEntry?.notice ?? state.notice ?? null),
    recovery: state.recoveryPending
      ? { notice: activeEntry?.operation?.error ?? state.notice ?? CONNECTED_CHAT_RECOVERY_PENDING_NOTICE }
      : null,
  });

  const panel = subject?.panel ?? null;
  const actions: ChatActions = {
    onDraftChange: (draft) => {
      if (groupSelected) groupSend?.setDraft(groupSelected, draft);
      else if (directSelected) controller?.setDraft(directSelected, draft);
    },
    onSend: groupSelected
      ? (groupSendable && model.composer.capability === 'ready' ? (text) => { void groupSend?.send(groupSelected, text); } : undefined)
      : directSelected && sendable && controller
        ? (text) => { void controller.send(directSelected, text); }
        : undefined,
    onLoadOlder: model.history.canLoadOlder
      ? () => {
        if (groupSelected) void groupController?.loadMore(groupSelected);
        else if (directSelected) void controller?.loadMore(directSelected);
      }
      : undefined,
    onRetryRead: controller
      ? () => {
        if (groupSelected) void groupController?.refresh(true);
        else if (state.status === 'error') void controller.retry();
        else void controller.refresh(true);
      }
      : undefined,
    onLookupUnknown: state.recoveryPending && controller ? () => { void controller.recover(); } : undefined,
    onAbandonUnknown: state.recoveryPending && controller ? () => controller.abandon() : undefined,
    onDismissUnknown: groupSelected && groupOperation?.status === 'unknown'
      ? () => groupSend?.dismissUnknown(groupSelected)
      : undefined,
    onOpenPanel: panel && openPanel ? () => openPanel(panel) : undefined,
    onOpenReference: (ref) => navigate({ page: 'feed', shareLink: ref }),
  };
  return { model, actions };
}
