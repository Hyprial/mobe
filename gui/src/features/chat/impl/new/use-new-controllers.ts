/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.2, §1.12, §2.2, §2.3, layer E):
 * - Both entry controllers read deliverable targets from the connection's shared `ConnectedChatController` so they
 *   reuse the already-loaded target directory; when `chatTargets` is provided without `messageRead`, a focused
 *   direct target fetch keeps the pages working honestly without fabricating data.
 * - `useChatNewController` navigates straight to `{ page: 'chat', targetUri }` on pick; `ChatView` owns the empty
 *   state and suggestion chips.
 * - `useGroupNewController` wraps `GroupAdminController` (`createGroup` / `retryCreateGroup`):
 *   - Form validation failures emit toasts (「先给群聊起个名字」「群聊名称最多 200 个字符」「至少选择一位成员」)
 *     without sending a request.
 *   - Success refreshes the shared directory (when present) and navigates to `{ page: 'chat', conversationId }`.
 *   - Definitive rejection emits toast 「创建群聊暂不可用。」 and preserves the form.
 *   - Unknown outcome stays in-place and retries with the exact same `idempotencyKey` via `retryCreateGroup`.
 *   - Refusals before dispatch are routed to `useNotifyUnavailable` by `GroupAdminController`.
 * - Candidate members intersect `targets` with `useAgentDirectory` when `capabilities.agents` is wired (matching
 *   `buildGroupMemberCandidates`); without an agents port, deliverable agent targets carrying `agentId` are listed.
 */
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { useNotifyUnavailable } from '../../../../components/notifications';
import type { SessionTarget } from '../../../../state/gui-view-model';
import type { GuiRoute } from '../../../../state/routes';
import { agentTargetDisplayName } from '../../../agent-chat';
import { useAgentDirectory } from '../../../agents';
import { useAvatars, type AvatarPorts } from '../../../avatar';
import {
  EMPTY_GROUP_ADMIN_SNAPSHOT,
  buildGroupMemberCandidates,
  isCanonicalAgentUri,
  useGroupAdmin,
  type ConnectedChatPort,
  type GroupAdminPort,
} from '../../../chat-channels';
import { useSharedConnectedChat } from '../controller/shared-connected-chat';
import type { ConversationPorts } from '../ports';
import { personName, useConversationPeople } from './use-conversation-people';
import {
  candidateAvatarKey,
  chatNewViewModel,
  groupNewViewModel,
  targetAvatarKey,
  validateGroupCreate,
  type ChatNewActions,
  type ChatNewSource,
  type ChatNewViewModel,
  type GroupCandidateSeed,
  type GroupNewActions,
  type GroupNewViewModel,
} from './new-view-model';

type Reporter = NonNullable<ConnectedChatPort['reportUnavailable']>;

const noSubscription = () => () => {};
const noSnapshot = () => null;

interface TargetsFeed {
  readonly source: ChatNewSource | null;
  readonly retry?: () => void;
  readonly refreshDirectory?: () => void;
}

function mapDirectTargetRow(row: {
  readonly targetUri: string;
  readonly targetKind: string;
  readonly deliverable: boolean;
  readonly agentId?: string | null;
  readonly displayName?: string | null;
}): SessionTarget {
  return {
    id: row.targetUri,
    agentId: row.agentId ?? null,
    kind: 'agent',
    displayName: agentTargetDisplayName(row),
    role: 'Agent',
    availability: 'available',
    avatarTone: 'grey',
    capabilities: [],
  };
}

function useDeliverableTargets(capabilities: GuiCapabilities, reportUnavailable: Reporter): TargetsFeed {
  const shared = useSharedConnectedChat(capabilities, reportUnavailable);
  const sharedSnapshot = useSyncExternalStore(
    shared?.subscribe ?? noSubscription,
    shared?.getSnapshot ?? noSnapshot,
  );
  const chatTargets = shared ? undefined : capabilities.chatTargets;
  const [directState, setDirectState] = useState<ChatNewSource>({ status: 'loading', targets: [] });
  const [reloadNonce, setReloadNonce] = useState(0);

  useEffect(() => {
    if (!chatTargets) return undefined;
    let cancelled = false;
    setDirectState((current) => ({ ...current, status: 'loading', error: null }));
    void chatTargets('agent').then(
      (rows) => {
        if (cancelled) return;
        const targets = rows
          .filter((row) => row.targetKind === 'agent' && row.deliverable && isCanonicalAgentUri(row.targetUri))
          .map(mapDirectTargetRow);
        setDirectState({ status: 'ready', targets, error: null });
      },
      (error: unknown) => {
        if (cancelled) return;
        const message = error instanceof Error && error.message ? error.message : '暂时读不到可对话的对象。';
        setDirectState({ status: 'error', targets: [], error: message });
      },
    );
    return () => {
      cancelled = true;
    };
  }, [chatTargets, reloadNonce]);

  if (shared && sharedSnapshot) {
    return {
      source: {
        status: sharedSnapshot.status,
        error: sharedSnapshot.error ?? null,
        targets: sharedSnapshot.targets,
      },
      retry: () => { void shared.retry(); },
      refreshDirectory: () => { void shared.refreshDirectory(); },
    };
  }
  if (chatTargets) {
    return {
      source: directState,
      retry: () => { setReloadNonce((count) => count + 1); },
    };
  }
  return { source: null };
}

export interface ChatNewControllerInput {
  readonly capabilities: GuiCapabilities;
  readonly navigate: (route: GuiRoute) => void;
  readonly backToChat?: () => void;
  readonly avatar?: AvatarPorts;
}

export interface ChatNewController {
  readonly model: ChatNewViewModel;
  readonly actions: ChatNewActions;
}

/** Controller for the `chat-new` target-picker page. */
export function useChatNewController({
  capabilities,
  navigate,
  backToChat,
  avatar,
}: ChatNewControllerInput): ChatNewController {
  const notifyUnavailable = useNotifyUnavailable();
  const reporterRef = useRef(notifyUnavailable);
  reporterRef.current = notifyUnavailable;
  const reportUnavailable = useCallback<Reporter>((subject, detail) => reporterRef.current(subject, detail), []);

  const feed = useDeliverableTargets(capabilities, reportUnavailable);
  const targets = feed.source?.targets ?? [];
  const avatarKeys = useMemo(
    () => targets.filter((target) => target.kind !== 'group').map(targetAvatarKey),
    [targets],
  );
  const avatars = useAvatars(avatar, avatarKeys);

  const model = useMemo(
    () => chatNewViewModel(capabilities.chatSend ? feed.source : null, avatars),
    [capabilities.chatSend, feed.source, avatars],
  );

  const actions: ChatNewActions = {
    onPickTarget: (targetId) => navigate({ page: 'chat', targetUri: targetId }),
    onRetry: feed.retry,
    onBack: backToChat,
  };

  return { model, actions };
}

export interface GroupNewControllerInput {
  readonly capabilities: GuiCapabilities;
  readonly navigate: (route: GuiRoute) => void;
  readonly toast: (message: string) => void;
  readonly backToChat?: () => void;
  readonly avatar?: AvatarPorts;
  readonly people?: ConversationPorts['people'];
}

export interface GroupNewController {
  readonly model: GroupNewViewModel;
  readonly actions: GroupNewActions;
}

/** Controller for the `group-new` page backed by `GroupAdminController`. */
export function useGroupNewController({
  capabilities,
  navigate,
  toast,
  backToChat,
  avatar,
  people,
}: GroupNewControllerInput): GroupNewController {
  const notifyUnavailable = useNotifyUnavailable();
  const reporterRef = useRef(notifyUnavailable);
  reporterRef.current = notifyUnavailable;
  const reportUnavailable = useCallback<Reporter>((subject, detail) => reporterRef.current(subject, detail), []);

  const feed = useDeliverableTargets(capabilities, reportUnavailable);
  const agentDirectory = useAgentDirectory(capabilities.agents);
  const roster = useConversationPeople(people);
  const self = capabilities.chatSession?.actor;

  const groupAdminPort = useMemo<GroupAdminPort | undefined>(
    () => (capabilities.groupAdmin ? { api: capabilities.groupAdmin, reportUnavailable } : undefined),
    [capabilities.groupAdmin, reportUnavailable],
  );
  const groupAdmin = useGroupAdmin(groupAdminPort);
  const groupAdminState = useSyncExternalStore(
    groupAdmin?.subscribe ?? noSubscription,
    groupAdmin?.getSnapshot ?? (() => EMPTY_GROUP_ADMIN_SNAPSHOT),
  );

  const [name, setName] = useState('');
  const [selectedIds, setSelectedIds] = useState<readonly string[]>([]);

  const hasAgentsList = capabilities.agents?.list !== undefined;
  const candidateSeeds = useMemo<readonly GroupCandidateSeed[]>(() => {
    const targets = feed.source?.targets ?? [];
    const seeds: GroupCandidateSeed[] = [];
    const seen = new Set<string>();
    if (hasAgentsList) {
      if (agentDirectory.status === 'ready') {
        for (const candidate of buildGroupMemberCandidates(targets, agentDirectory.rows)) {
          if (seen.has(candidate.memberId)) continue;
          seen.add(candidate.memberId);
          seeds.push({ id: candidate.memberId, name: candidate.displayName, kind: 'agent' });
        }
      }
    } else {
      for (const target of targets) {
        if (target.kind !== 'agent') continue;
        const memberId = typeof target.agentId === 'string' ? target.agentId.trim() : '';
        if (!memberId || seen.has(memberId)) continue;
        seen.add(memberId);
        seeds.push({ id: memberId, name: target.displayName || memberId, kind: 'agent' });
      }
    }
    for (const person of roster.rows) {
      if (!person.owner) continue;
      const id = `user:${person.owner}`;
      if (id === self || seen.has(id)) continue;
      seen.add(id);
      seeds.push({ id, name: personName(person) ?? id, kind: 'user' });
    }
    return seeds;
  }, [feed.source?.targets, hasAgentsList, agentDirectory.status, agentDirectory.rows, roster.rows, self]);

  const candidateStatus = useMemo<'loading' | 'ready' | 'error'>(() => {
    const targetStatus = feed.source?.status ?? 'ready';
    const agentsLoading = hasAgentsList && (agentDirectory.status === 'loading' || agentDirectory.status === 'unwired');
    const agentsError = hasAgentsList && agentDirectory.status === 'error';
    if (targetStatus === 'loading' || agentsLoading || roster.status === 'loading') return 'loading';
    if (targetStatus === 'error' || agentsError || roster.status === 'error') return 'error';
    return 'ready';
  }, [feed.source?.status, hasAgentsList, agentDirectory.status, roster.status]);

  const candidateError = feed.source?.error
    ?? (hasAgentsList && agentDirectory.status === 'error' ? (agentDirectory.error ?? null) : null)
    ?? (roster.status === 'error' ? '暂时读不到成员目录。' : null);

  const avatarKeys = useMemo(() => candidateSeeds.map(candidateAvatarKey), [candidateSeeds]);
  const avatars = useAvatars(avatar, avatarKeys);

  const model = useMemo(
    () => groupNewViewModel({
      available: groupAdmin !== null,
      candidateStatus,
      candidateError,
      candidates: candidateSeeds,
      name,
      selectedIds,
      createState: groupAdminState.create,
      avatars,
    }),
    [groupAdmin, candidateStatus, candidateError, candidateSeeds, name, selectedIds, groupAdminState.create, avatars],
  );

  const handleName = useCallback((next: string) => {
    setName(next);
    if (groupAdmin?.getSnapshot().create.status === 'rejected') groupAdmin.dismissCreateState();
  }, [groupAdmin]);

  const handleToggle = useCallback((candidateId: string, checked: boolean) => {
    setSelectedIds((current) => (
      checked
        ? (current.includes(candidateId) ? current : [...current, candidateId])
        : current.filter((id) => id !== candidateId)
    ));
    if (groupAdmin?.getSnapshot().create.status === 'rejected') groupAdmin.dismissCreateState();
  }, [groupAdmin]);

  const finishCreate = useCallback((conversationId: string) => {
    feed.refreshDirectory?.();
    navigate({ page: 'chat', conversationId });
  }, [feed.refreshDirectory, navigate]);

  const handleCreate = useCallback(() => {
    if (!groupAdmin) return;
    const validation = validateGroupCreate(name, selectedIds);
    if (!validation.ok) {
      toast(validation.error.toast);
      return;
    }
    void groupAdmin.createGroup(validation.title, validation.members).then((detail) => {
      if (detail) {
        finishCreate(detail.conversationId);
        return;
      }
      if (groupAdmin.getSnapshot().create.status === 'rejected') {
        toast('创建群聊暂不可用。');
      }
    });
  }, [groupAdmin, name, selectedIds, toast, finishCreate]);

  const handleRetryCreate = useCallback(() => {
    if (!groupAdmin) return;
    void groupAdmin.retryCreateGroup().then((detail) => {
      if (detail) {
        finishCreate(detail.conversationId);
        return;
      }
      if (groupAdmin.getSnapshot().create.status === 'rejected') {
        toast('创建群聊暂不可用。');
      }
    });
  }, [groupAdmin, finishCreate, toast]);

  const handleRetryCandidates = useCallback(() => {
    feed.retry?.();
    if (capabilities.agents) agentDirectory.reload();
    if (people) roster.retry();
  }, [feed.retry, capabilities.agents, agentDirectory.reload, people, roster.retry]);

  const actions: GroupNewActions = {
    onName: handleName,
    onToggle: handleToggle,
    onCreate: groupAdmin ? handleCreate : undefined,
    onRetryCreate: groupAdmin && groupAdminState.create.status === 'unknown' ? handleRetryCreate : undefined,
    onRetryCandidates: feed.retry || capabilities.agents || people ? handleRetryCandidates : undefined,
    onBack: backToChat,
  };

  return { model, actions };
}
