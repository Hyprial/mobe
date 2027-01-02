/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.2, §1.12, §2.2, §2.3, layer E):
 * - Both entry controllers read deliverable targets from the connection's shared `ConnectedChatController` so they
 *   recheck the direct picker on entry without resetting chat history; when `chatTargets` is provided without `messageRead`, a focused
 *   direct target fetch keeps the pages working honestly without fabricating data.
 * - `useChatNewController` navigates straight to `{ page: 'chat', targetUri }` on pick; `ChatView` owns the empty
 *   state and suggestion chips.
 * - `useGroupNewController` wraps `GroupAdminController` (`createGroup` / `retryCreateGroup`):
 *   - Form validation failures emit toasts (「先给群聊起个名字」「群聊名称最多 200 个字符」「至少选择一位成员」)
 *     without sending a request.
 *   - Success refreshes the shared directory (when present) and navigates to `{ page: 'chat', conversationId }`.
 *   - Definitive rejection emits the shared unavailable toast for 创建群聊 (`unavailableText`, built at run time like
 *     every refusal, so no copy is added to the unavailable-copy ledger) and preserves the form.
 *   - Unknown outcome stays in-place and retries with the exact same `idempotencyKey` via `retryCreateGroup`.
 *   - Refusals before dispatch are routed to `useNotifyUnavailable` by `GroupAdminController`.
 * - Candidate members intersect `targets` with `useAgentDirectory` when `capabilities.agents` is wired (matching
 *   `buildGroupMemberCandidates`); without an agents port, deliverable agent targets carrying `agentId` are listed.
 * - DEV-UI-04 (2026-12-12): adds search state, explicit cancel, organization setup navigation (`navigate({ page: 'org' })`)
 *   with owner-scoped `history.state` draft persistence and candidate revalidation on restore, factual owner/device
 *   attribution from agent/org/people directories, and cross-owner refusal visibility without replaying unknown creates.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { useNotifyUnavailable, type Notify } from '../../../../components/notifications';
import type { SessionTarget } from '../../../../state/gui-view-model';
import type { GuiRoute } from '../../../../state/routes';
import { readableName, unnamedPerson, userAddress } from '../../../../lib/user-address';
import { agentTargetDisplayName } from '../../../agent-chat';
import { useAgentDirectory } from '../../../agents';
import { useAvatars, type AvatarPorts } from '../../../avatar';
import {
  buildGroupMemberCandidates,
  isCanonicalAgentUri,
  type ConnectedChatPort,
} from '../../../chat-channels';
import { resolveViewedOrgId, useOrgDomain } from '../../../org';
import { useGroupRoster } from '../members/use-group-roster';
import { creationFor, originalCreation, verifiedSeat } from './creation/confirmed';
import { useCreation } from './creation/use-creation';
import { useSharedConnectedChat } from '../controller/shared-connected-chat';
import { useSharedGroupAdmin } from '../controller/shared-group-admin';
import type { ConversationPorts } from '../ports';
import {
  clearGroupDraft,
  parseAgentUriAttribution,
  readGroupDraft,
  revalidateDraftMembers,
  saveGroupDraft,
} from './group-draft';
import { thisDevice, useViewedOrgSelf } from './peer-identity';
import { personName, useConversationPeople } from './use-conversation-people';
import {
  candidateAvatarKey,
  chatNewViewModel,
  groupNewViewModel,
  targetAvatarKey,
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
  readonly refreshDirectory?: (conversationId: string) => void;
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

function useDeliverableTargets(capabilities: GuiCapabilities, reportUnavailable: Reporter, refreshOnOpen = false): TargetsFeed {
  const shared = useSharedConnectedChat(capabilities, reportUnavailable);
  const sharedSnapshot = useSyncExternalStore(
    shared?.subscribe ?? noSubscription,
    shared?.getSnapshot ?? noSnapshot,
  );
  useLayoutEffect(() => {
    if (refreshOnOpen) void shared?.refreshTargets();
  }, [shared, refreshOnOpen]);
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
    const refresh = sharedSnapshot.targetRefresh;
    if (refreshOnOpen && refresh) {
      return { source: { ...refresh, targets: [] }, retry: () => { void shared.refreshTargets(); } };
    }
    return {
      source: {
        status: sharedSnapshot.status,
        error: sharedSnapshot.error ?? null,
        targets: sharedSnapshot.targets,
      },
      retry: () => { void shared.retry(); },
      refreshDirectory: conversationId => { void shared.refreshDirectory(conversationId); },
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
  readonly currentOrgId?: string | null;
  readonly capabilities: GuiCapabilities;
  readonly navigate: (route: GuiRoute) => void;
  readonly backToChat?: () => void;
  readonly avatar?: AvatarPorts;
  readonly people?: ConversationPorts['people'];
}

export interface ChatNewController {
  readonly model: ChatNewViewModel;
  readonly actions: ChatNewActions;
}

/** Controller for the `chat-new` target-picker page. */
export function useChatNewController({
  currentOrgId,
  capabilities,
  navigate,
  backToChat,
  avatar,
  people,
}: ChatNewControllerInput): ChatNewController {
  const notifyUnavailable = useNotifyUnavailable();
  const reporterRef = useRef(notifyUnavailable);
  reporterRef.current = notifyUnavailable;
  const reportUnavailable = useCallback<Reporter>((subject, detail) => reporterRef.current(subject, detail), []);

  const feed = useDeliverableTargets(capabilities, reportUnavailable, Boolean(capabilities.chatSend));
  const targets = feed.source?.targets ?? [];
  const avatarKeys = useMemo(
    () => targets.filter((target) => target.kind !== 'group').map(targetAvatarKey),
    [targets],
  );
  const avatars = useAvatars(avatar, avatarKeys);

  const { self: orgSelf } = useViewedOrgSelf(currentOrgId ?? null);
  const ownRows = useAgentDirectory(capabilities.agents).rows;
  const { self, local } = thisDevice(ownRows, orgSelf);
  const { rows: peopleRows } = useConversationPeople(self ? people : undefined);
  const model = chatNewViewModel(capabilities.chatSend ? feed.source : null, avatars, { self, local, people: peopleRows });

  const actions: ChatNewActions = {
    onPickTarget: (targetId) => navigate({ page: 'chat', targetUri: targetId }),
    onRetry: feed.retry,
    onBack: backToChat,
  };

  return { model, actions };
}

export interface GroupNewControllerInput {
  readonly currentOrgId?: string | null;
  readonly onCreateOrg?: () => void;
  readonly capabilities: GuiCapabilities;
  readonly navigate: (route: GuiRoute) => void;
  readonly notify: Notify;
  readonly backToChat?: () => void;
  readonly avatar?: AvatarPorts;
  readonly people?: ConversationPorts['people'];
}

export interface GroupNewController {
  readonly model: GroupNewViewModel;
  readonly actions: GroupNewActions;
}

export function useGroupNewController({
  currentOrgId,
  capabilities,
  navigate,
  notify,
  backToChat,
  avatar,
  people,
  onCreateOrg,
}: GroupNewControllerInput): GroupNewController {
  const notifyUnavailable = useNotifyUnavailable();
  const reporterRef = useRef(notifyUnavailable);
  reporterRef.current = notifyUnavailable;
  const reportUnavailable = useCallback<Reporter>((subject, detail) => reporterRef.current(subject, detail), []);

  const org = useOrgDomain();
  const groupOrg = currentOrgId ?? resolveViewedOrgId(null, org.snapshot);
  const draftScope = capabilities.chatSession;
  const actor = userAddress(draftScope?.actor);
  const scope = JSON.stringify([actor, draftScope?.generation, groupOrg]);
  const roster = useGroupRoster(groupOrg, scope, true, { keepLoaded: true });
  const { refreshDirectory, retry, candidateSeeds: seeds, candidateStatus, candidateError } =
    useGroupCandidates(capabilities, reportUnavailable, people, true, groupOrg);
  const candidateSeeds = useMemo(() => seeds.filter(row => row.kind === 'agent' ? !row.reference : Boolean(groupOrg))
    .map(row => {
      if (row.kind === 'agent') return row;
      const seat = verifiedSeat(org.snapshot, groupOrg, actor, row.id);
      const blocked = roster.reason(row) ?? (seat ? undefined : '请重新核对组织成员身份。');
      return { ...row, seat, blocked };
    }), [seeds, groupOrg, org.snapshot, actor, roster.reason]);
  const { controller: groupAdmin, snapshot: groupAdminState } = useSharedGroupAdmin(capabilities.groupAdmin, reportUnavailable);
  const state = groupAdminState.create;
  const original = originalCreation(groupAdmin, state, scope);
  const unsettled = state.status === 'pending' || state.status === 'unknown';
  const pending = unsettled && groupAdmin ? creationFor(groupAdmin).pending : undefined;
  const otherScope = unsettled && pending && pending.key === state.idempotencyKey && pending.plan.scope !== scope;
  function restoreForm() {
    const saved = original || (unsettled && !draftScope && !otherScope)
      ? null : readGroupDraft(capabilities.groupAdmin, draftScope, groupOrg, !unsettled);
    const title = original?.title ?? saved?.title ?? '';
    const memberIds = original?.selected.map(row => row.id) ?? saved?.memberIds.filter(id =>
      !id.startsWith('user:') || (groupOrg && saved.orgId === groupOrg)) ?? [];
    return { scope, groupAdmin, saved, title, memberIds };
  }
  const [initial, setInitial] = useState(restoreForm);
  const awaitingOrg = useRef(false);
  const restoredMembers = useRef(initial.saved?.memberIds);
  const [name, setName] = useState(initial.title);
  const [selectedIds, setSelectedIds] = useState<readonly string[]>(initial.memberIds);
  const [searchQuery, setSearchQuery] = useState('');

  if (initial.scope !== scope || initial.groupAdmin !== groupAdmin) {
    const next = restoreForm();
    setInitial(next);
    setName(next.title);
    setSearchQuery('');
    setSelectedIds(next.memberIds);
  }

  useLayoutEffect(() => {
    awaitingOrg.current = groupOrg === null && initial.saved?.awaitingOrg === true;
    restoredMembers.current = initial.saved?.memberIds;
    if (groupOrg && initial.saved?.orgId === null) {
      saveGroupDraft(capabilities.groupAdmin, draftScope,
        { orgId: groupOrg, title: initial.title, memberIds: initial.memberIds }, true, 'finish');
    }
  }, [initial]);

  const creation = useCreation({
    capabilities, controller: groupAdmin, scope, state: groupAdminState.create, org, orgId: groupOrg, actor,
    candidates: candidateSeeds, notify,
    finish(id) {
      awaitingOrg.current = false;
      clearGroupDraft(capabilities.groupAdmin, draftScope, groupOrg);
      setName('');
      setSelectedIds([]);
      refreshDirectory?.(id);
      navigate({ page: 'chat', conversationId: id, ...(groupOrg ? { orgId: groupOrg } : {}) });
    },
  });
  const eligibleIds = useMemo(() => new Set(candidateSeeds.filter(seed => !seed.blocked).map(seed => seed.id)), [candidateSeeds]);
  const isUnknown = groupAdminState.create.status === 'unknown';
  const isBusy = creation.busy || groupAdminState.create.status === 'pending';
  const partial = creation.partial;
  const draft = useMemo(() => ({ title: name, memberIds: selectedIds, orgId: groupOrg }), [name, selectedIds, groupOrg]);

  useLayoutEffect(() => {
    if (!partial) return;
    awaitingOrg.current = false;
    restoredMembers.current = undefined;
    clearGroupDraft(capabilities.groupAdmin, draftScope, groupOrg);
    setName('');
    setSelectedIds(current => current.length ? [] : current);
  }, [partial, capabilities.groupAdmin, draftScope, groupOrg]);

  useEffect(() => {
    if (candidateStatus !== 'ready' || isUnknown || isBusy) return;
    const restored = restoredMembers.current;
    if ((roster.pending || org.snapshot.status === 'loading') && restored?.some(id => id.startsWith('user:'))) return;
    if (restored) {
      restoredMembers.current = undefined;
      const removed = restored.length - revalidateDraftMembers(restored, eligibleIds).length;
      if (removed) notify({ tone: 'warning', text: `草稿中有 ${removed} 位成员已无法加入，请重新核对已选成员。` });
    }
    setSelectedIds((current) => {
      const next = revalidateDraftMembers(current, eligibleIds);
      return next.length === current.length ? current : next;
    });
  }, [candidateStatus, eligibleIds, isUnknown, isBusy, notify, roster.pending, org.snapshot.status]);

  useEffect(() => {
    if (isUnknown || isBusy || partial) return;
    if (name.length === 0 && selectedIds.length === 0) {
      clearGroupDraft(capabilities.groupAdmin, draftScope, groupOrg);
      return;
    }
    saveGroupDraft(capabilities.groupAdmin, draftScope, draft, false, awaitingOrg.current ? 'start' : undefined);
  }, [capabilities.groupAdmin, draftScope, isBusy, isUnknown, partial, draft, name, selectedIds, groupOrg]);

  useEffect(() => {
    if (typeof window === 'undefined') return undefined;
    const handleBeforeUnload = () => {
      if (partial || ((isUnknown || isBusy) && !otherScope)) return;
      if (name.trim().length === 0 && selectedIds.length === 0) return;
      saveGroupDraft(capabilities.groupAdmin, draftScope, draft, true, awaitingOrg.current ? 'start' : undefined);
    };
    window.addEventListener('beforeunload', handleBeforeUnload);
    return () => window.removeEventListener('beforeunload', handleBeforeUnload);
  }, [capabilities.groupAdmin, draftScope, isBusy, isUnknown, otherScope, partial, draft, name, selectedIds]);

  const needsOrg = org.provided && org.snapshot.status === 'ready' && org.snapshot.orgs?.length === 0;
  const orgSetupLabel = needsOrg
    ? '先创建组织'
    : '前往组织设置';

  const avatarKeys = useMemo(() => candidateSeeds.map(candidateAvatarKey), [candidateSeeds]);
  const avatars = useAvatars(avatar, avatarKeys);
  const model = groupNewViewModel({
    available: groupAdmin !== null,
    candidateStatus,
    candidateError,
    candidates: candidateSeeds,
    name,
    searchQuery,
    selectedIds,
    createState: groupAdminState.create,
    avatars,
    orgSetupLabel,
  });

  const actions: GroupNewActions = {
    onName: (nextName) => {
      if (groupAdminState.create.status === 'rejected') groupAdmin?.dismissCreateState();
      setName(nextName);
    },
    onSearch: setSearchQuery,
    onToggle: (id, checked) => {
      if (groupAdminState.create.status === 'rejected') groupAdmin?.dismissCreateState();
      setSelectedIds(current => checked ? [...new Set([...current, id])] : current.filter(row => row !== id));
    },
    onCreate: groupAdmin ? () => creation.create(name, selectedIds) : undefined,
    onCancel: () => {
      if (isUnknown || isBusy) return;
      awaitingOrg.current = false;
      clearGroupDraft(capabilities.groupAdmin, draftScope, groupOrg);
      if (groupAdminState.create.status === 'rejected') groupAdmin?.dismissCreateState();
      setName('');
      setSelectedIds([]);
      setSearchQuery('');
      backToChat?.();
    },
    onOpenOrgSetup: () => {
      if (isUnknown || isBusy) return;
      awaitingOrg.current = needsOrg;
      saveGroupDraft(capabilities.groupAdmin, draftScope, draft, true, needsOrg ? 'start' : undefined);
      if (needsOrg && onCreateOrg) onCreateOrg();
      else navigate({ page: 'org' });
    },
    onVerifyCreate: creation.onVerifyCreate,
    onRetryCreate: creation.onRetryCreate,
    onOpenCreated: creation.onOpenCreated,
    onConfirmRetry: creation.onConfirmRetry,
    onCancelRetry: creation.onCancelRetry,
    onRefreshRoster: roster.reload,
    onDismissCreate: groupAdmin && !isBusy && (groupAdminState.create.status === 'unknown' || groupAdminState.create.status === 'rejected')
      ? () => groupAdmin.dismissCreateState() : undefined,
    onRetryCandidates: retry,
    onBack: backToChat,
  };
  return { model: { ...model, status: partial ? 'ready' : model.status, partial,
    busy: isBusy, canCreate: model.canCreate && !isBusy && !partial, rosterHint: roster.hint,
    verification: creation.verification, retryConfirmation: creation.retryConfirmation }, actions };
}

export function useGroupCandidates(capabilities: GuiCapabilities, reportUnavailable: Reporter,
  people: ConversationPorts['people'], enabled = true, groupOrg?: string | null) {
  const feed = useDeliverableTargets(capabilities, reportUnavailable, enabled && groupOrg === undefined);
  const agentDirectory = useAgentDirectory(enabled ? capabilities.agents : undefined);
  const roster = useConversationPeople(enabled ? people : undefined);
  const org = useOrgDomain();
  const self = userAddress(capabilities.chatSession?.actor);
  const hasAgentsList = enabled && capabilities.agents?.list !== undefined;
  const ownerDisplayNames = useMemo(() => {
    const map = new Map<string, string>();
    for (const detail of Object.values(org.snapshot.details)) {
      for (const person of detail.people ?? []) {
        if (person.account && readableName(person.displayName)) map.set(person.account, person.displayName);
      }
    }
    for (const person of roster.rows) {
      const label = personName(person);
      if (person.owner && label) map.set(person.owner, label);
    }
    return map;
  }, [org.snapshot.details, roster.rows]);

  const orgAgentsById = useMemo(() => {
    const map = new Map<string, { readonly ownerLabel: string; readonly machineLabel: string }>();
    for (const records of Object.values(org.snapshot.orgAgentDirectory ?? {})) {
      for (const record of records ?? []) {
        map.set(record.id, { ownerLabel: record.ownerLabel, machineLabel: record.machineLabel });
      }
    }
    return map;
  }, [org.snapshot.orgAgentDirectory]);

  const candidateSeeds = useMemo<readonly GroupCandidateSeed[]>(() => {
    const targets = feed.source?.targets ?? [];
    const directory = groupOrg ? org.snapshot.orgAgentDirectory?.[groupOrg] ?? [] : [];
    const scoped = (uri: string) => groupOrg ? { reference: `org/${encodeURIComponent(groupOrg)}/${uri}` } : {};
    const seeds: GroupCandidateSeed[] = [];
    const seen = new Set<string>();
    const agentById = new Map(agentDirectory.rows.flatMap((row) => (row.agentId ? [[row.agentId, row] as const] : [])));
    const agentByUri = new Map(agentDirectory.rows.map((row) => [row.uri, row] as const));
    const resolveOwnerLabel = (rawOwner: string | null | undefined) => {
      const trimmed = rawOwner?.trim() ?? '';
      if (!trimmed) return null;
      return ownerDisplayNames.get(trimmed.replace(/^user:/, '')) ?? readableName(trimmed) ?? null;
    };

    if (hasAgentsList) {
      if (agentDirectory.status === 'ready') {
        for (const candidate of buildGroupMemberCandidates(targets, agentDirectory.rows, [], directory)) {
          if (seen.has(candidate.memberId)) continue;
          seen.add(candidate.memberId);
          const row = agentById.get(candidate.memberId) ?? agentByUri.get(candidate.uri);
          const orgMeta = orgAgentsById.get(candidate.memberId);
          const parsed = parseAgentUriAttribution(candidate.uri);
          const ownerLabel = resolveOwnerLabel(row?.owner || orgMeta?.ownerLabel || parsed.owner);
          const deviceLabel = (row?.host || orgMeta?.machineLabel || parsed.device)?.trim() || null;
          seeds.push({ id: candidate.memberId, name: candidate.displayName, kind: 'agent', ownerLabel, deviceLabel,
            ...(candidate.remote ? scoped(candidate.uri) : {}) });
        }
      }
    } else {
      for (const target of targets) {
        if (target.kind !== 'agent') continue;
        const memberId = typeof target.agentId === 'string' ? target.agentId.trim() : '';
        if (!memberId || seen.has(memberId)) continue;
        seen.add(memberId);
        const orgMeta = orgAgentsById.get(memberId);
        const parsed = parseAgentUriAttribution(target.id);
        const ownerLabel = resolveOwnerLabel(orgMeta?.ownerLabel || parsed.owner);
        const deviceLabel = (orgMeta?.machineLabel || parsed.device)?.trim() || null;
        seeds.push({ id: memberId, name: target.displayName || memberId, kind: 'agent', ownerLabel, deviceLabel });
      }
    }
    if (groupOrg) {
      const localNames = new Map<string, string>();
      for (const row of roster.rows) {
        if (row.kind !== 'member' || !row.owner) continue;
        const name = readableName(row.displayName) ?? readableName(row.nickname) ?? readableName(row.realName);
        if (name) localNames.set(row.owner, name);
      }
      for (const person of org.snapshot.details[groupOrg]?.people ?? []) {
        const account = person.account.replace(/^user:/, '');
        const id = `user:${account}`;
        if (person.isMe || !person.account || id === self || seen.has(id)) continue;
        seen.add(id);
        const label = readableName(person.displayName);
        seeds.push({ id, kind: 'user',
          name: (label && label !== account ? label : localNames.get(account)) ?? label ?? unnamedPerson(id),
          ownerLabel: readableName(person.account) ?? null, ...scoped(id) });
      }
      return seeds;
    }
    for (const person of roster.rows) {
      if (!person.owner) continue;
      const id = `user:${person.owner}`;
      if (id === self || seen.has(id)) continue;
      seen.add(id);
      seeds.push({ id, name: personName(person) ?? unnamedPerson(id), kind: 'user', ownerLabel: readableName(person.owner) ?? null });
    }
    return seeds;
  }, [feed.source?.targets, hasAgentsList, agentDirectory.status, agentDirectory.rows, roster.rows, self, ownerDisplayNames, orgAgentsById, groupOrg, org.snapshot]);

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

  return {
    candidateSeeds,
    candidateStatus,
    candidateError,
    agentRows: agentDirectory.rows,
    peopleRows: roster.rows,
    refreshDirectory: feed.refreshDirectory,
    retry: feed.retry || hasAgentsList || people ? () => {
      feed.retry?.();
      if (hasAgentsList) agentDirectory.reload();
      if (people) roster.retry();
    } : undefined,
  };
}
