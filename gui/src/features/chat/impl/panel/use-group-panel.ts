/**
 * Decision record (GUI rework P1 layer F, 2026-12-09; P1-plan §1.13–§1.15):
 * - Members come from the group admin controller shared with the chat page, so the panel, the mention picker and
 *   group creation read `conversations.get` once and keep one unsettled key per write.
 * - 「管理成员」 needs `canManageMembers === true` and a served member write; 「＋ 添加成员」 and 「移除」 inside it each
 *   need their own method.
 * - Members are added one at a time in selection order. The first refusal or unknown result stops the run.
 * - Checking candidates, continuing and cancelling send nothing. A confirmation keeps the ids it was opened with; when
 *   one of them, the group, the organisation or the permission changes, it closes and the members are read again (#2433).
 * - DEV-UI-04 (2026-12-12): adds search and surviving selected summary in add-members view, explicit cancel
 *   without discarding unknown operations, factual owner/device/addedBy attribution, separate ordinary member
 *   agent application and manager approval actions (without granting permissions),
 *   and unavailable notifications when group title/avatar edit ports are absent.
 * - #2429 (2026-12-24): an opaque account id is never shown as a name. An owner or adder without a name is left out; a
 *   member or applicant without one is 「联系人」 with the end of the address, as in the recent chats.
 */
import { useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { defaultMobeLook, type AvatarSubject } from '../../../../components/avatar';
import { useNotifyUnavailable, type Notify } from '../../../../components/notifications';
import { isCanonicalUserUri, readableName, unnamedPerson, userAddress } from '../../../../lib/user-address';
import type { GuiRoute, ObjectPanelSubject } from '../../../../state/routes';
import { avatarKey, useAvatar, useAvatars, type AvatarKey, type ResolvedAvatar } from '../../../avatar';
import type { GroupDetail, GroupMember } from '../../../chat-channels';
import { resolveViewedOrgId, useOrgDomain } from '../../../org';
import { useGroupRoster } from '../members/use-group-roster';
import { useSharedGroupAdmin } from '../controller/shared-group-admin';
import { verifiedSeat } from '../new/creation/confirmed';
import { formatAgentAttribution, matchesMemberQuery, parseAgentUriAttribution } from '../new/group-draft';
import { candidateAvatarKey, type GroupCandidateSeed } from '../new/new-view-model';
import { personName } from '../new/use-conversation-people';
import { useGroupCandidates } from '../new/use-new-controllers';
import type { ConversationPorts } from '../ports';
import { usePanelDeparture } from '../departure/progress';
import type { GroupPanelActions, GroupPanelConfirm, GroupPanelModel, PanelMember } from './group-panel-model';
import { useGroupTitle } from './use-group-title';

type Reporter = Parameters<ReturnType<typeof useNotifyUnavailable>>;

export interface GroupPanelInput {
  readonly startAdding?: boolean;
  readonly currentOrgId?: string | null;
  readonly conversationId: string;
  readonly capabilities: GuiCapabilities;
  readonly ports: ConversationPorts | undefined;
  readonly canCall: (method: string) => boolean;
  readonly canChangeAvatar: boolean;
  readonly navigate: (route: GuiRoute) => void;
  readonly openPanel: (subject: ObjectPanelSubject | null) => void;
  readonly notify: Notify;
}

const USER_PREFIX = 'user:';

type MemberRequest =
  | { readonly kind: 'add'; readonly seeds: readonly GroupCandidateSeed[] }
  | { readonly kind: 'remove'; readonly memberId: string; readonly joinedAtMs: number };

function canManageRoot(detail: GroupDetail | undefined | null, id: string) {
  return detail?.canManageMembers === true && detail.conversationId === id
    && (detail.groupId ?? id) === id && Boolean(detail.self) && detail.self === detail.createdBy;
}

function sameMembership(members: readonly GroupMember[], request: Extract<MemberRequest, { kind: 'remove' }>) {
  const row = members.find(member => member.memberId === request.memberId);
  return row?.manager === false && Number.isFinite(request.joinedAtMs) && row.joinedAtMs === request.joinedAtMs;
}

function alreadyInGroup(members: readonly GroupMember[], seeds: readonly GroupCandidateSeed[]) {
  return members.some(row => seeds.some(seed => row.memberId === seed.id || row.address === (seed.reference ?? seed.id)));
}

function sameCandidate(seed: GroupCandidateSeed, current: GroupCandidateSeed | undefined) {
  return current?.kind === seed.kind && current.reference === seed.reference
    && (seed.kind !== 'user' || Boolean(seed.seat && current.seat === seed.seat));
}

function memberKey(member: Pick<GroupMember, 'kind' | 'memberId'>): AvatarKey {
  return member.kind === 'user'
    ? avatarKey({ kind: 'user', owner: member.memberId.startsWith(USER_PREFIX) ? member.memberId.slice(USER_PREFIX.length) : member.memberId })
    : avatarKey({ kind: 'agent', agentId: member.memberId });
}

export function memberSubject(member: Pick<GroupMember, 'kind' | 'memberId'>): ObjectPanelSubject | null {
  if (member.kind === 'agent') return member.memberId ? { kind: 'agent', agentId: member.memberId } : null;
  const owner = member.memberId.startsWith(USER_PREFIX) ? member.memberId.slice(USER_PREFIX.length) : '';
  return owner ? { kind: 'person', userId: owner } : null;
}

function avatarOf(kind: 'user' | 'agent', id: string, name: string, resolved: ResolvedAvatar | undefined): AvatarSubject {
  return { kind: kind === 'user' ? 'person' : 'agent', name, image: resolved?.image ?? null, look: resolved ? resolved.look : defaultMobeLook(id) };
}

function ownerIdFromMember(memberId: string): string {
  return memberId.startsWith(USER_PREFIX) ? memberId.slice(USER_PREFIX.length) : memberId;
}

function distinguishPeople(members: readonly PanelMember[], candidates: readonly PanelMember[]) {
  const seen = new Map<string, string>();
  const repeated = new Set<string>();
  for (const { id, label } of [...members, ...candidates]) {
    if (seen.has(label) && seen.get(label) !== id) repeated.add(label);
    seen.set(label, id);
  }
  const withAccount = (row: PanelMember): PanelMember => row.accountLabel && repeated.has(row.label)
    ? { ...row, choiceLabel: `${row.label} ${row.accountLabel}` }
    : row;
  return { panelMembers: members.map(withAccount), candidateRows: candidates.map(withAccount) };
}

export function useGroupPanel(input: GroupPanelInput): { readonly model: GroupPanelModel; readonly actions: GroupPanelActions } {
  const { conversationId: id, capabilities, ports, canCall, navigate, openPanel, notify } = input;
  const notifyUnavailable = useNotifyUnavailable();
  const notifyRef = useRef(notifyUnavailable);
  notifyRef.current = notifyUnavailable;
  const report = useCallback((...args: Reporter) => notifyRef.current(...args), []);

  const org = useOrgDomain();
  const { controller, snapshot } = useSharedGroupAdmin(capabilities.groupAdmin, report);
  const [requestedView, setView] = useState<GroupPanelModel['view']>(input.startAdding ? 'add' : 'members');
  const entry = snapshot.groups[id];
  const detail = entry?.status === 'ready' ? entry.detail : undefined;
  const actor = userAddress(capabilities.chatSession?.actor);
  const generation = capabilities.chatSession?.generation;
  const pairedOwner = userAddress(capabilities.pairedAccount?.owner);
  const sameCaller = !actor || detail?.self === actor
    || (pairedOwner === actor && isCanonicalUserUri(actor)
      && /^user:[^\s:]+$/.test(detail?.self ?? '') && !isCanonicalUserUri(detail?.self));
  const manager = Boolean(controller) && canManageRoot(detail, id) && sameCaller;
  const canAdd = manager && canCall('conversations.members.add');
  const canRemove = manager && canCall('conversations.members.remove');
  const canManage = canAdd || canRemove;
  const allowedView = requestedView === 'add' && !canAdd ? 'manage' : requestedView;
  const view = allowedView === 'manage' && !canManage ? 'members' : allowedView;
  const [request, setRequest] = useState<MemberRequest | null>(null);
  const [checking, setChecking] = useState(false);
  const [draft, setDraft] = useState<string | null>(null);
  const [addQuery, setAddQuery] = useState('');
  const [selected, setSelected] = useState<readonly string[]>([]);
  const [attempted, setAttempted] = useState<{
    readonly id: string;
    readonly seed: GroupCandidateSeed;
  } | null>(null);
  const groupOrg = resolveViewedOrgId(input.currentOrgId ?? null, org.snapshot);
  useLayoutEffect(() => {
    setSelected([]);
    setAddQuery('');
    setAttempted(null);
    setRequest(null);
  }, [controller, id, groupOrg, actor, generation, detail?.self, canAdd, canRemove]);
  const memberView = useRef<symbol | null>(null);
  const activeRequest = useRef<MemberRequest | null>(null);
  const { currentSnapshot, subscribeSnapshot } = org;
  const sameSeats = useCallback((seeds: readonly GroupCandidateSeed[]) => {
    const snapshot = currentSnapshot();
    return seeds.every(seed => seed.kind !== 'user'
      || (seed.seat && verifiedSeat(snapshot, groupOrg, actor, seed.id) === seed.seat));
  }, [currentSnapshot, groupOrg, actor]);
  useLayoutEffect(() => {
    memberView.current = Symbol();
    setChecking(false);
    return () => { memberView.current = null; };
  }, [controller, id, view, groupOrg, actor, generation, detail?.self, canAdd, canRemove]);
  const previousOrg = useRef(groupOrg);
  useLayoutEffect(() => {
    const background = previousOrg.current !== groupOrg;
    previousOrg.current = groupOrg;
    if (controller) void controller.loadMembers(id, { background });
  }, [controller, id, groupOrg, actor, generation]);

  const title = useGroupTitle(ports?.setTitle, id);
  const shownTitle = title.state.title ?? detail?.title ?? id;
  const members = useMemo(() => detail?.members ?? [], [detail]);
  const membershipRole: GroupPanelModel['membershipRole'] = detail?.canManageMembers === true
    ? 'manager'
    : detail?.canManageMembers === false
      ? 'member'
      : 'unknown';

  const candidates = useGroupCandidates(capabilities, report, ports?.people, true, groupOrg);
  const present = useMemo(() => new Set(members.map(row => row.memberId)), [members]);
  const roster = useGroupRoster(groupOrg, id, view === 'add');
  const openSeeds = useMemo(() => candidates.candidateSeeds.filter(seed => !present.has(seed.id)).map(seed => {
    if (seed.kind !== 'user') return seed;
    const seat = verifiedSeat(org.snapshot, groupOrg, actor, seed.id);
    const blocked = roster.reason(seed) ?? (seat ? undefined : '请重新核对组织成员身份。');
    return { ...seed, seat, blocked };
  }), [candidates.candidateSeeds, present, org.snapshot, groupOrg, actor, roster.reason]);
  const ownAdd = snapshot.addMembers[id];
  const retainedSeed = ownAdd?.status === 'rejected' || ownAdd?.status === 'pending' ? attempted?.seed : undefined;
  const displaySeeds = useMemo(() => {
    if (!retainedSeed || openSeeds.some(seed => seed.id === retainedSeed.id)) return openSeeds;
    return [...openSeeds, retainedSeed];
  }, [openSeeds, retainedSeed]);

  const eligible = useMemo(() => new Map(openSeeds.filter(seed => !seed.blocked).map(seed => [seed.id, seed])), [openSeeds]);
  const eligibleNow = useRef(eligible);
  useLayoutEffect(() => { eligibleNow.current = eligible; }, [eligible]);
  const remaining = selected.filter(member => eligible.has(member));

  const keys = useMemo(() => [...members.map(memberKey), ...displaySeeds.map(candidateAvatarKey)], [members, displaySeeds]);
  const avatars = useAvatars(ports?.avatar, keys);
  const groupAvatar = useAvatar(ports?.avatar, avatarKey({ kind: 'group', conversationId: id }));

  const ownerNames = useMemo(() => {
    const map = new Map<string, string>();
    for (const orgDetail of Object.values(org.snapshot.details)) {
      for (const person of orgDetail.people ?? []) {
        if (person.account && readableName(person.displayName)) map.set(person.account, person.displayName);
      }
    }
    for (const person of candidates.peopleRows) {
      const label = personName(person);
      if (person.owner && label) map.set(person.owner, label);
    }
    for (const row of members) {
      if (row.kind === 'user' && readableName(row.displayName)) {
        map.set(ownerIdFromMember(row.memberId), row.displayName);
      }
    }
    return map;
  }, [org.snapshot.details, candidates.peopleRows, members]);

  const agentMetaById = useMemo(() => {
    const map = new Map<string, { readonly owner?: string; readonly device?: string }>();
    for (const records of Object.values(org.snapshot.orgAgentDirectory ?? {})) {
      for (const record of records ?? []) {
        map.set(record.id, { owner: record.ownerLabel, device: record.machineLabel });
      }
    }
    for (const row of candidates.agentRows) {
      if (row.agentId) map.set(row.agentId, { owner: row.owner, device: row.host });
    }
    return map;
  }, [org.snapshot.orgAgentDirectory, candidates.agentRows]);

  const selfActor = detail?.self ?? actor;

  const memberRows = useMemo<readonly PanelMember[]>(() => members.map((row) => {
    const resolveOwner = (rawOwner: string | null | undefined) => {
      const trimmed = rawOwner?.trim() ?? '';
      if (!trimmed) return null;
      return ownerNames.get(ownerIdFromMember(trimmed)) ?? readableName(trimmed) ?? null;
    };
    const resolveAddedBy = (addedBy: string) => {
      if (!addedBy) return null;
      if (selfActor && addedBy === selfActor) return '你';
      const existing = members.find((m) => m.memberId === addedBy && readableName(m.displayName));
      if (existing) return existing.displayName;
      return resolveOwner(ownerIdFromMember(addedBy));
    };

    const meta = row.kind === 'agent' ? agentMetaById.get(row.memberId) : undefined;
    const parsed = row.kind === 'agent' ? parseAgentUriAttribution(row.address) : { owner: null, device: null };
    const ownerLabel = row.kind === 'agent' ? resolveOwner(meta?.owner || parsed.owner) : null;
    const deviceLabel = row.kind === 'agent' ? ((meta?.device || parsed.device)?.trim() || null) : null;
    const isSelfAddedCreator = row.addedBy === row.memberId;
    const addedByLabel = isSelfAddedCreator ? null : resolveAddedBy(row.addedBy);

    const label = row.kind === 'agent' ? row.displayName || row.memberId
      : readableName(row.displayName) ?? ownerNames.get(ownerIdFromMember(row.memberId))
        ?? readableName(row.memberId) ?? unnamedPerson(row.memberId);
    const parts: string[] = [];
    if (row.kind === 'agent') {
      parts.push(formatAgentAttribution(ownerLabel, deviceLabel) ?? 'Agent');
    } else {
      parts.push('成员');
      if (row.manager) parts.push('管理员');
    }
    if (addedByLabel) parts.push(addedByLabel === '你' ? '由你添加' : `由 ${addedByLabel} 添加`);

    const publishKey = `${id}:${row.memberId}`;
    const publishError = snapshot.publishError?.groupId === id && snapshot.publishError.memberId === row.memberId
      ? snapshot.publishError.message : null;
    return {
      id: row.memberId,
      label,
      accountLabel: row.kind === 'user' ? `@${ownerIdFromMember(row.memberId)}` : undefined,
      removable: canRemove && !row.manager && row.memberId !== detail?.createdBy && Number.isFinite(row.joinedAtMs),
      typeLabel: parts.join(' · '),
      ownerLabel,
      deviceLabel,
      addedByLabel,
      canPublish: row.canPublish ?? (row.manager || detail?.createdBy === row.memberId),
      publishBusy: snapshot.publishPending[publishKey] === true,
      publishError,
      avatar: avatarOf(row.kind, row.memberId, label, avatars.get(memberKey(row))),
      subject: memberSubject(row),
    };
  }), [members, avatars, ownerNames, agentMetaById, selfActor, id, detail?.createdBy, snapshot.publishPending, snapshot.publishError, canRemove]);

  const choices = useMemo<readonly PanelMember[]>(() => displaySeeds.map((seed) => {
    const typeLabel = seed.kind === 'agent'
      ? (formatAgentAttribution(seed.ownerLabel, seed.deviceLabel) ?? 'Agent')
      : seed.ownerLabel && seed.ownerLabel !== seed.name
        ? `成员 · ${seed.ownerLabel}`
        : '成员';
    return {
      id: seed.id,
      label: seed.name,
      accountLabel: seed.kind === 'user' ? `@${ownerIdFromMember(seed.id)}` : undefined,
      blocked: seed.blocked ?? roster.reason(seed),
      typeLabel,
      ownerLabel: seed.ownerLabel ?? null,
      deviceLabel: seed.deviceLabel ?? null,
      avatar: avatarOf(seed.kind, seed.id, seed.name, avatars.get(candidateAvatarKey(seed))),
      subject: null,
    };
  }), [displaySeeds, avatars, roster.reason]);

  const { panelMembers, candidateRows } = useMemo(() => distinguishPeople(memberRows, choices), [memberRows, choices]);

  const unknownAdd = ownAdd?.status === 'unknown' ? ownAdd : null;
  const unknownSeed = unknownAdd && candidates.candidateSeeds.find(seed =>
    seed.id === unknownAdd.identity?.id || (seed.reference ?? seed.id) === unknownAdd.member);
  const unknownId = unknownAdd ? unknownSeed?.id || unknownAdd.identity?.id || unknownAdd.member : null;
  const joined = unknownAdd && members.find(row => row.memberId === unknownId || row.address === unknownAdd.member);
  const unknownLabel = joined?.displayName || unknownSeed?.name || unknownAdd?.identity?.name || unknownId;
  const failed: GroupPanelModel['add']['failed'] = unknownAdd && unknownId
    ? {
      id: joined?.memberId ?? unknownId,
      notice: unknownAdd.message,
      crossOwner: false,
      targetNotice: joined ? `${unknownLabel} 已在群里。` : `添加 ${unknownLabel}`,
    }
    : ownAdd?.status === 'rejected' && attempted
      ? {
        id: attempted.id,
        code: ownAdd.code,
        notice: ownAdd.message,
        crossOwner: ownAdd.code === 'UNSUPPORTED_TARGET',
      }
      : null;

  const visibleCandidates = useMemo(() => candidateRows.filter((row) =>
    row.id === failed?.id
    || matchesMemberQuery(addQuery, [row.label, row.choiceLabel, row.accountLabel, row.id, row.typeLabel, row.ownerLabel, row.deviceLabel]),
  ), [candidateRows, addQuery, failed?.id]);

  const selectedItems = useMemo(() => {
    const byId = new Map(candidateRows.map((row) => [row.id, row]));
    const items: { readonly id: string; readonly label: string }[] = [];
    for (const memberId of remaining) {
      const row = byId.get(memberId);
      if (row) items.push({ id: row.id, label: row.choiceLabel ?? row.label });
    }
    return items;
  }, [candidateRows, remaining]);

  const ownRemoval = snapshot.removeMembers[id];
  const operationOpen = checking || [ownAdd, ownRemoval].some(state => state?.status === 'pending' || state?.status === 'unknown');
  const confirm = useMemo<GroupPanelConfirm | null>(() => {
    if (!request || operationOpen) return null;
    if (request.kind === 'remove') {
      const target = panelMembers.find(row => row.id === request.memberId);
      return view === 'manage' && target?.removable && sameMembership(members, request) ? { kind: 'remove', target } : null;
    }
    const targets = request.seeds.flatMap(seed => sameCandidate(seed, eligible.get(seed.id))
      ? candidateRows.filter(row => row.id === seed.id) : []);
    return view === 'add' && targets.length === request.seeds.length ? { kind: 'add', targets } : null;
  }, [request, operationOpen, panelMembers, members, candidateRows, eligible, view]);
  const invalidateRequest = useCallback((stale: MemberRequest, refresh = true) => {
    activeRequest.current = null;
    setRequest(null);
    if (stale.kind === 'add') setSelected([]);
    if (refresh && controller) void controller.loadMembers(id, { background: true });
  }, [controller, id]);
  useLayoutEffect(() => {
    activeRequest.current = request;
    if (!request) return;
    if (!confirm) return invalidateRequest(request);
    if (request.kind !== 'add' || !controller) return;
    const reads = controller.observeMemberReads(id, observed => {
      if (activeRequest.current === request && alreadyInGroup(observed, request.seeds)) invalidateRequest(request, false);
    });
    const unsubscribe = request.seeds.some(seed => seed.kind === 'user') ? subscribeSnapshot(() => {
      if (activeRequest.current === request && !sameSeats(request.seeds)) invalidateRequest(request);
    }) : undefined;
    return () => {
      reads.stop();
      unsubscribe?.();
    };
  }, [controller, id, request, confirm, invalidateRequest, subscribeSnapshot, sameSeats]);

  const leaveAdd = (next: 'members' | 'edit' | 'manage') => {
    memberView.current = null;
    setView(next);
  };
  const submit = async () => {
    const scope = memberView.current;
    if (!controller || !confirm || !request || scope === null || activeRequest.current !== request) return;
    activeRequest.current = null;
    setRequest(null);
    setChecking(true);
    const readCurrent = async () => {
      const current = await controller.loadMembers(id, { background: true });
      return memberView.current === scope && canManageRoot(current, id) && current?.self === detail?.self ? current : null;
    };
    let pending = request.kind === 'add' ? request.seeds : [];
    let unsent = pending;
    let invalid = false;
    const stillValid = (observed?: readonly GroupMember[]) => {
      if (invalid || memberView.current !== scope) return false;
      if (!sameSeats(pending) || (observed && alreadyInGroup(observed, unsent))) {
        invalid = true;
        setSelected([]);
      }
      return !invalid;
    };
    const unsubscribe = pending.some(seed => seed.kind === 'user') ? subscribeSnapshot(stillValid) : undefined;
    const reads = pending.length ? controller.observeMemberReads(id, stillValid) : undefined;
    const unsubscribeGroup = pending.length ? controller.subscribe(() => {
      const group = controller.getSnapshot().groups[id];
      if (group?.status === 'ready') stillValid(group.detail.members);
    }) : undefined;
    const refreshRoster = async () => {
      if (!groupOrg) return false;
      const prior = org.currentSnapshot().details[groupOrg];
      const response = await org.gateway.loadOrgDetail(groupOrg, { requireApplied: true }).catch(() => null);
      return response?.kind === 'ok' && memberView.current === scope
        && org.currentSnapshot().details[groupOrg] !== prior;
    };
    try {
      if (request.kind === 'remove') {
        const current = await readCurrent();
        if (confirm.kind === 'remove' && current && sameMembership(current.members, request)) {
          await controller.removeMember(id, request.memberId, confirm.target.label);
        }
        return;
      }
      for (const [index, seed] of request.seeds.entries()) {
        pending = request.seeds.slice(index);
        const ready = stillValid() && (seed.kind !== 'user' || await refreshRoster());
        const current = ready ? await readCurrent() : null;
        const candidate = eligibleNow.current.get(seed.id);
        const reference = seed.reference ?? seed.id;
        if (!current || reads?.pending() || !sameCandidate(seed, candidate) || !stillValid(current.members)) {
          if (memberView.current === scope) setSelected([]);
          return;
        }
        unsent = pending.slice(1);
        setAttempted({ id: seed.id, seed });
        const result = await controller.addMember(id, reference, { id: seed.id, name: seed.name });
        if (!result || !stillValid(result.members)) return;
        setSelected(current => current.filter(row => row !== seed.id));
      }
      setAttempted(null);
      setAddQuery('');
      leaveAdd('manage');
    } finally {
      reads?.stop();
      unsubscribeGroup?.();
      unsubscribe?.();
      if (memberView.current === scope) setChecking(false);
    }
  };

  const status: GroupPanelModel['status'] = !controller ? 'error'
    : entry?.status ?? 'loading';

  const model: GroupPanelModel = {
    id,
    view,
    confirm,
    operationOpen,
    unconfirmedAdd: unknownAdd ? unknownLabel : null,
    removal: ownRemoval ? {
      id: ownRemoval.memberId,
      name: ownRemoval.name,
      status: ownRemoval.status,
      notice: ownRemoval.status === 'pending' ? '正在移除…' : ownRemoval.message,
    } : null,
    title: shownTitle,
    titleDraft: draft ?? shownTitle,
    avatar: { kind: 'group', name: shownTitle, image: groupAvatar.image, members: [] },
    status,
    error: !controller ? '暂时读不到群成员。' : entry?.status === 'error' ? entry.message : null,
    members: panelMembers,
    membershipRole,
    titleWrite: { busy: title.state.phase === 'busy', unknown: title.state.phase === 'unknown', error: title.state.error },
    add: {
      busy: checking || ownAdd?.status === 'pending',
      status: candidates.candidateStatus === 'ready' || candidateRows.length > 0 ? 'ready' : candidates.candidateStatus,
      error: candidates.candidateError,
      searchQuery: addQuery,
      scopeHint: roster.hint,
      candidates: candidateRows,
      visibleCandidates,
      selected: remaining,
      selectedItems,
      failed,
    },
  };

  const nameApplicationParty = (uri: string): string => {
    if (uri.startsWith(USER_PREFIX)) return ownerNames.get(ownerIdFromMember(uri)) ?? readableName(uri) ?? unnamedPerson(uri);
    const member = members.find(row => row.address === uri)?.displayName;
    const { owner } = parseAgentUriAttribution(uri);
    return member || (owner === null || readableName(owner) ? uri : `未知 Agent · ${uri.slice(-4)}`);
  };

  const edit = title.edit;
  const leave = usePanelDeparture(capabilities, id, detail?.self);
  const cancelAddition = () => {
    if (ownAdd?.status === 'pending' || ownAdd?.status === 'unknown') return;
    if (ownAdd?.status === 'rejected') controller?.dismissAddMemberState(id);
    setSelected([]);
    setAddQuery('');
    setAttempted(null);
    leaveAdd('manage');
  };
  const actions: GroupPanelActions = {
    onClose: () => { memberView.current = null; openPanel(null); },
    onBack: () => { leaveAdd(view === 'add' ? 'manage' : 'members'); setDraft(null); edit?.clearError(); },
    onRetryRead: controller ? () => { void controller.loadMembers(id); } : undefined,
    onOpenMember: subject => { memberView.current = null; openPanel(subject); },
    onEdit: status === 'ready' ? () => leaveAdd('edit') : undefined,
    onAvatar: status === 'ready'
      ? (input.canChangeAvatar
        ? () => navigate({ page: 'avatar', subject: { kind: 'group', conversationId: id } })
        : () => report('更换群头像', { code: 'GUI_CAPABILITY_UNAVAILABLE', source: 'group-avatar' }))
      : undefined,
    onTitleDraft: value => { setDraft(value); edit?.clearError(); },
    onSaveTitle: status === 'ready'
      ? (edit
        ? () => {
          void edit.save(draft ?? shownTitle, false, report, notify).then(ok => { if (ok) { setDraft(null); setView('members'); } });
        }
        : () => report('修改群聊名称', { code: 'METHOD_NOT_FOUND', source: 'conversations.title.set' }))
      : undefined,
    onConfirmTitle: edit && title.state.phase === 'unknown' ? () => {
      void edit.save(draft ?? shownTitle, true, report, notify).then(ok => { if (ok) { setDraft(null); setView('members'); } });
    } : undefined,
    onManage: canManage ? () => leaveAdd('manage') : undefined,
    onRemove: canRemove && !operationOpen ? memberId => {
      const target = members.find(row => row.memberId === memberId);
      if (!target || target.manager || !Number.isFinite(target.joinedAtMs)) return;
      if (ownRemoval) controller?.dismissRemoveMemberState(id);
      setRequest({ kind: 'remove', memberId, joinedAtMs: target.joinedAtMs });
    } : undefined,
    onConfirm: () => { void submit(); },
    onCancelConfirm: () => {
      activeRequest.current = null;
      setRequest(null);
      if (confirm?.kind === 'add') cancelAddition();
    },
    onVerify: unknownAdd || ownRemoval?.status === 'unknown' ? () => { void controller?.loadMembers(id, { background: true }); } : undefined,
    onDismissRemove: ownRemoval && ownRemoval.status !== 'pending' ? () => controller?.dismissRemoveMemberState(id) : undefined,
    onAdd: canAdd ? () => { setAddQuery(''); setView('add'); } : undefined,
    leave: status === 'ready' && view === 'members' && membershipRole === 'member' ? leave : undefined,
    onApplyAgent: status === 'ready' && membershipRole === 'member'
      ? () => report('申请带入 Agent', { code: 'GUI_CAPABILITY_UNAVAILABLE', source: 'group-member-request' })
      : undefined,
    review: status === 'ready' && membershipRole === 'manager' && capabilities.groupAdmin?.admission
      && canCall('conversations.admission') ? {
        send: capabilities.groupAdmin.admission,
        label: nameApplicationParty,
        refresh: () => { void controller?.loadMembers(id, { background: true }); },
      } : undefined,
    onSearchCandidates: setAddQuery,
    onToggle: (member, checked) => setSelected(current =>
      checked && eligible.has(member) ? [...new Set([...current, member])] : current.filter(row => row !== member)),
    onReviewSelected: () => {
      if (!canAdd || remaining.length === 0 || failed || operationOpen) return;
      if (ownRemoval) controller?.dismissRemoveMemberState(id);
      setRequest({ kind: 'add', seeds: remaining.map(member => eligible.get(member)!) });
    },
    onCancelAdd: cancelAddition,
    onRetryCandidates: candidates.retry,
    onRefreshRoster: roster.reload ? () => { setSelected([]); roster.reload?.(); } : undefined,
    onDismissMember: controller && failed ? () => {
      controller.dismissAddMemberState(id);
      setSelected(unknownAdd ? [] : selected.filter(row => row !== failed.id));
      setAttempted(null);
    } : undefined,
    onTogglePublish: status === 'ready' && membershipRole === 'manager'
      && Boolean(capabilities.groupAdmin?.setMemberPublish) && canCall('conversations.members.publish.set')
      ? (memberId, canPublish) => { void controller?.setMemberPublish(id, memberId, canPublish); }
      : undefined,
  };
  return { model, actions };
}
