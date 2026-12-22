/**
 * Decision record (GUI rework P1 layer F, 2026-12-09; P1-plan §1.13–§1.15):
 * - Members come from the group admin controller shared with the chat page, so the panel, the mention picker and
 *   group creation read `conversations.get` once and keep one unsettled key per write.
 * - 「＋ 添加成员」 needs `canManageMembers === true` and a served `conversations.members.add`.
 * - Members are added one at a time in selection order. The first refusal or unknown result stops the run and
 *   stays on its row even if the live directory removes that candidate. An unknown result offers 重试 with
 *   the same key, every failure offers 放弃. Nothing is resent automatically.
 * - Removing members has no entry (owner decision #4); the controller keeps the adapter.
 * - DEV-UI-04 (2026-12-12): adds search and surviving selected summary in add-members view, explicit cancel
 *   without discarding unknown operations, factual owner/device/addedBy attribution, separate ordinary member
 *   agent application and manager approval actions (without granting permissions),
 *   and unavailable notifications when group title/avatar edit ports are absent.
 */
import { useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { defaultMobeLook, type AvatarSubject } from '../../../../components/avatar';
import { useNotifyUnavailable, type Notify } from '../../../../components/notifications';
import type { GuiRoute, ObjectPanelSubject } from '../../../../state/routes';
import { avatarKey, useAvatar, useAvatars, type AvatarKey, type ResolvedAvatar } from '../../../avatar';
import type { GroupMember } from '../../../chat-channels';
import { resolveViewedOrgId, useOrgDomain } from '../../../org';
import { useGroupRoster } from '../members/use-group-roster';
import { useSharedGroupAdmin } from '../controller/shared-group-admin';
import { formatAgentAttribution, matchesMemberQuery, parseAgentUriAttribution } from '../new/group-draft';
import { candidateAvatarKey, type GroupCandidateSeed } from '../new/new-view-model';
import { personName } from '../new/use-conversation-people';
import { useGroupCandidates } from '../new/use-new-controllers';
import type { ConversationPorts } from '../ports';
import type { GroupPanelActions, GroupPanelModel, PanelMember } from './group-panel-model';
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
  const canAdd = Boolean(controller) && detail?.canManageMembers === true && canCall('conversations.members.add');
  const view = requestedView === 'add' && !canAdd ? 'members' : requestedView;
  const [draft, setDraft] = useState<string | null>(null);
  const [addQuery, setAddQuery] = useState('');
  const [selected, setSelected] = useState<readonly string[]>([]);
  const [attempted, setAttempted] = useState<{
    readonly id: string;
    readonly seed: GroupCandidateSeed | undefined;
  } | null>(null);
  const groupOrg = resolveViewedOrgId(input.currentOrgId ?? null, org.snapshot);
  useLayoutEffect(() => {
    setSelected([]);
    setAddQuery('');
    setAttempted(null);
  }, [id, groupOrg]);
  const addView = useRef<symbol | null>(null);
  const addRun = useRef<symbol | null>(null);
  useLayoutEffect(() => {
    if (view === 'add') addView.current = Symbol();
    return () => { addView.current = null; };
  }, [controller, id, view, groupOrg]);
  useLayoutEffect(() => {
    if (controller) void controller.loadMembers(id);
  }, [controller, id]);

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
  const openSeeds = useMemo(() => candidates.candidateSeeds.filter(seed => !present.has(seed.id)), [candidates.candidateSeeds, present]);
  const add = snapshot.addMember;
  const ownAdd = add.status !== 'idle' && add.groupId === id ? add : null;
  const retainedSeed = ownAdd ? attempted?.seed : undefined;
  const displaySeeds = useMemo(() => {
    if (!retainedSeed || openSeeds.some(seed => seed.id === retainedSeed.id)) return openSeeds;
    return [...openSeeds, retainedSeed];
  }, [openSeeds, retainedSeed]);

  const eligible = useMemo(() => new Set(openSeeds.filter(seed => !roster.reason(seed)).map(seed => seed.id)), [openSeeds, roster.reason]);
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
        if (person.account && person.displayName) map.set(person.account, person.displayName);
      }
    }
    for (const person of candidates.peopleRows) {
      const label = personName(person);
      if (person.owner && label) map.set(person.owner, label);
    }
    for (const row of members) {
      if (row.kind === 'user' && row.displayName) {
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

  const selfActor = detail?.self ?? capabilities.chatSession?.actor;

  const panelMembers = useMemo<readonly PanelMember[]>(() => members.map((row) => {
    const resolveOwner = (rawOwner: string | null | undefined) => {
      const trimmed = rawOwner?.trim() ?? '';
      if (!trimmed) return null;
      return ownerNames.get(trimmed) ?? trimmed;
    };
    const resolveAddedBy = (addedBy: string) => {
      if (!addedBy) return null;
      if (selfActor && addedBy === selfActor) return '你';
      const existing = members.find((m) => m.memberId === addedBy && m.displayName);
      if (existing) return existing.displayName;
      return resolveOwner(ownerIdFromMember(addedBy));
    };

    const meta = row.kind === 'agent' ? agentMetaById.get(row.memberId) : undefined;
    const parsed = row.kind === 'agent' ? parseAgentUriAttribution(row.address) : { owner: null, device: null };
    const ownerLabel = row.kind === 'agent' ? resolveOwner(meta?.owner || parsed.owner) : null;
    const deviceLabel = row.kind === 'agent' ? ((meta?.device || parsed.device)?.trim() || null) : null;
    const isSelfAddedCreator = row.addedBy === row.memberId;
    const addedByLabel = isSelfAddedCreator ? null : resolveAddedBy(row.addedBy);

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
      label: row.displayName || row.memberId,
      typeLabel: parts.join(' · '),
      ownerLabel,
      deviceLabel,
      addedByLabel,
      canPublish: row.canPublish ?? (row.manager || detail?.createdBy === row.memberId),
      publishBusy: snapshot.publishPending[publishKey] === true,
      publishError,
      avatar: avatarOf(row.kind, row.memberId, row.displayName || row.memberId, avatars.get(memberKey(row))),
      subject: memberSubject(row),
    };
  }), [members, avatars, ownerNames, agentMetaById, selfActor, id, detail?.createdBy, snapshot.publishPending, snapshot.publishError]);

  const candidateRows = useMemo<readonly PanelMember[]>(() => displaySeeds.map((seed) => {
    const typeLabel = seed.kind === 'agent'
      ? (formatAgentAttribution(seed.ownerLabel, seed.deviceLabel) ?? 'Agent')
      : seed.ownerLabel && seed.ownerLabel !== seed.name
        ? `成员 · ${seed.ownerLabel}`
        : '成员';
    return {
      id: seed.id,
      label: seed.name,
      blocked: roster.reason(seed),
      typeLabel,
      ownerLabel: seed.ownerLabel ?? null,
      deviceLabel: seed.deviceLabel ?? null,
      avatar: avatarOf(seed.kind, seed.id, seed.name, avatars.get(candidateAvatarKey(seed))),
      subject: null,
    };
  }), [displaySeeds, avatars, roster.reason]);

  const failedId = ownAdd?.status === 'unknown'
    ? displaySeeds.find(seed => seed.reference === ownAdd.member)?.id ?? ownAdd.member
    : ownAdd?.status === 'rejected' ? attempted?.id ?? null : null;
  const failedCode = ownAdd?.status === 'rejected' ? ownAdd.code : undefined;
  const failed = ownAdd && failedId && (ownAdd.status === 'unknown' || ownAdd.status === 'rejected')
    ? { id: failedId, code: failedCode, notice: ownAdd.message, crossOwner: failedCode === 'UNSUPPORTED_TARGET' }
    : null;

  const visibleCandidates = useMemo(() => candidateRows.filter((row) =>
    row.id === failed?.id
    || matchesMemberQuery(addQuery, [row.label, row.id, row.typeLabel, row.ownerLabel, row.deviceLabel]),
  ), [candidateRows, addQuery, failed?.id]);

  const selectedItems = useMemo(() => {
    const byId = new Map(candidateRows.map((row) => [row.id, row]));
    const items: { readonly id: string; readonly label: string }[] = [];
    for (const memberId of remaining) {
      const row = byId.get(memberId);
      if (row) items.push({ id: row.id, label: row.label });
    }
    return items;
  }, [candidateRows, remaining]);

  const leaveAdd = (next: 'members' | 'edit') => {
    addView.current = null;
    setView(next);
  };
  const runAdds = async (queue: readonly string[], retryMember?: string) => {
    const scope = addView.current;
    if (!controller || scope === null || addRun.current !== null || controller.getSnapshot().addMember.status === 'pending') return;
    addRun.current = scope;
    try {
      const membersToAdd = retryMember ? [retryMember, ...queue.filter(member => member !== retryMember)] : queue;
      for (const member of membersToAdd) {
        const seed = openSeeds.find(row => row.id === member);
        if (member !== retryMember && (!seed || !eligibleNow.current.has(member))) return;
        setAttempted(current => {
          const previousSeed = current?.id === member ? current.seed : undefined;
          return { id: member, seed: seed ?? previousSeed };
        });
        const result = member === retryMember ? await controller.retryAddMember() : await controller.addMember(id, seed?.reference ?? member);
        if (addView.current !== scope || !result) return;
        setSelected(current => current.filter(row => row !== member));
      }
      setAttempted(null);
      setAddQuery('');
      leaveAdd('members');
    } finally {
      addRun.current = null;
    }
  };

  const status: GroupPanelModel['status'] = !controller ? 'error'
    : entry?.status ?? 'loading';

  const model: GroupPanelModel = {
    id,
    view,
    title: shownTitle,
    titleDraft: draft ?? shownTitle,
    avatar: { kind: 'group', name: shownTitle, image: groupAvatar.image, members: [] },
    status,
    error: !controller ? '暂时读不到群成员。' : entry?.status === 'error' ? entry.message : null,
    members: panelMembers,
    membershipRole,
    titleWrite: { busy: title.state.phase === 'busy', unknown: title.state.phase === 'unknown', error: title.state.error },
    add: {
      busy: ownAdd?.status === 'pending',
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

  const edit = title.edit;
  const authority = org.snapshot.orgs?.find(row => row.id === groupOrg && row.lifecycle === 'active'
    && row.authorityDevice === true && (!row.authority || row.authority.syncState === 'ready'));
  const local = candidates.candidateStatus === 'ready' ? candidates.agentRows : [];
  const session = capabilities.chatSession;
  const admission = capabilities.groupAdmin?.admission;
  const actions: GroupPanelActions = {
    onClose: () => { addView.current = null; openPanel(null); },
    onBack: () => { leaveAdd('members'); setDraft(null); edit?.clearError(); },
    onRetryRead: controller ? () => { void controller.loadMembers(id); } : undefined,
    onOpenMember: subject => { addView.current = null; openPanel(subject); },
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
    onAdd: canAdd ? () => { setAddQuery(''); setView('add'); } : undefined,
    onApplyAgent: status === 'ready' && membershipRole === 'member'
      ? () => report('申请带入 Agent', { code: 'GUI_CAPABILITY_UNAVAILABLE', source: 'group-member-request' })
      : undefined,
    reception: status === 'ready' && admission && canCall('conversations.admission') && membershipRole === 'manager'
      && canCall('conversations.reception') && detail?.self && detail.self === detail.createdBy && session
      && members.some(row => row.kind === 'user' && row.memberId === detail.self && row.manager) ? {
        send: admission,
        scope: JSON.stringify([groupOrg, session.actor, session.generation, detail.createdBy, detail.title,
          members.map(row => [row.memberId, row.address, row.joinedAtMs])]),
        org: authority,
        label: key => org.snapshot.orgs?.find(row => row.id === key)?.name || key,
        choices: authority ? members.flatMap(member => {
          const address = member.address;
          if (member.kind !== 'agent' || !address) return [];
          const rows = local.filter(row => row.agentId === member.memberId && row.uri === address);
          if (rows.length !== 1 || rows[0].runState.runtime === 'offline') return [];
          return [{ address, name: rows[0].displayName, host: rows[0].host }];
        }) : [],
      } : undefined,
    review: status === 'ready' && membershipRole === 'manager' && capabilities.groupAdmin?.admission
      && canCall('conversations.admission') ? {
        send: capabilities.groupAdmin.admission,
        label: uri => members.find(row => row.address === uri)?.displayName || uri,
        refresh: () => { void controller?.loadMembers(id, { background: true }); },
      } : undefined,
    onSearchCandidates: setAddQuery,
    onToggle: (member, checked) => setSelected(current =>
      checked && eligible.has(member) ? [...new Set([...current, member])] : current.filter(row => row !== member)),
    onAddSelected: () => { if (canAdd && remaining.length > 0 && !failed) void runAdds(remaining); },
    onCancelAdd: () => {
      if (ownAdd?.status === 'pending' || ownAdd?.status === 'unknown') return;
      if (ownAdd?.status === 'rejected') controller?.dismissAddMemberState();
      setSelected([]);
      setAddQuery('');
      setAttempted(null);
      leaveAdd('members');
    },
    onRetryCandidates: candidates.retry,
    onRefreshRoster: roster.reload ? () => { setSelected([]); roster.reload?.(); } : undefined,
    onRetryMember: ownAdd?.status === 'unknown' ? () => { void runAdds(remaining, failedId ?? ownAdd.member); } : undefined,
    onDismissMember: controller && failed ? () => {
      controller.dismissAddMemberState();
      const rest = selected.filter(row => row !== failed.id);
      setSelected(rest);
      setAttempted(null);
    } : undefined,
    onTogglePublish: status === 'ready' && membershipRole === 'manager'
      && Boolean(capabilities.groupAdmin?.setMemberPublish) && canCall('conversations.members.publish.set')
      ? (memberId, canPublish) => { void controller?.setMemberPublish(id, memberId, canPublish); }
      : undefined,
  };
  return { model, actions };
}
