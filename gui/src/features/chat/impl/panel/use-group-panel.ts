/**
 * Decision record (GUI rework P1 layer F, 2026-12-09; P1-plan §1.13–§1.15):
 * - Members come from the group admin controller shared with the chat page, so the panel, the mention picker and
 *   group creation read `conversations.get` once and keep one unsettled key per write.
 * - 「编辑」 appears only when the `conversations.title.set` port exists; avatar permission is not predicted, the
 *   avatar page owns its refusals. 「＋ 添加成员」 needs `canManageMembers === true` and a served
 *   `conversations.members.add`.
 * - Members are added one at a time in selection order. The first refusal or unknown result stops the run and
 *   stays on its row: an unknown result offers 重试 with the same key, every failure offers 放弃. Nothing is
 *   resent automatically.
 * - Removing members has no entry (owner decision #4); the controller keeps the adapter.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { defaultMobeLook, type AvatarSubject } from '../../../../components/avatar';
import { useNotifyUnavailable, type Notify } from '../../../../components/notifications';
import type { GuiRoute, ObjectPanelSubject } from '../../../../state/routes';
import { avatarKey, useAvatar, useAvatars, type AvatarKey, type ResolvedAvatar } from '../../../avatar';
import type { GroupMember } from '../../../chat-channels';
import { useSharedGroupAdmin } from '../controller/shared-group-admin';
import { candidateAvatarKey } from '../new/new-view-model';
import { useGroupCandidates } from '../new/use-new-controllers';
import type { ConversationPorts } from '../ports';
import type { GroupPanelActions, GroupPanelModel, PanelMember } from './group-panel-model';
import { useGroupTitle } from './use-group-title';

type Reporter = Parameters<ReturnType<typeof useNotifyUnavailable>>;

export interface GroupPanelInput {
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

export function useGroupPanel(input: GroupPanelInput): { readonly model: GroupPanelModel; readonly actions: GroupPanelActions } {
  const { conversationId: id, capabilities, ports, canCall, navigate, openPanel, notify } = input;
  const notifyUnavailable = useNotifyUnavailable();
  const notifyRef = useRef(notifyUnavailable);
  notifyRef.current = notifyUnavailable;
  const report = useCallback((...args: Reporter) => notifyRef.current(...args), []);

  const { controller, snapshot } = useSharedGroupAdmin(capabilities.groupAdmin, report);
  const [view, setView] = useState<GroupPanelModel['view']>('members');
  const [draft, setDraft] = useState<string | null>(null);
  const [selected, setSelected] = useState<readonly string[]>([]);
  const [stoppedAt, setStoppedAt] = useState<string | null>(null);
  const addView = useRef<symbol | null>(null);
  const addRun = useRef<symbol | null>(null);
  useLayoutEffect(() => {
    if (view === 'add') addView.current = Symbol();
    return () => { addView.current = null; };
  }, [controller, id, view]);
  useEffect(() => {
    if (controller) void controller.ensureMembersLoaded(id, { requireManagementPermission: true });
  }, [controller, id]);

  const entry = snapshot.groups[id];
  const detail = entry?.detail;
  const title = useGroupTitle(ports?.setTitle, id);
  const shownTitle = title.state.title ?? detail?.title ?? id;
  const members = useMemo(() => detail?.members ?? [], [detail]);
  const canAdd = Boolean(controller) && detail?.canManageMembers === true && canCall('conversations.members.add');

  const candidates = useGroupCandidates(capabilities, report, ports?.people, view === 'add');
  const present = useMemo(() => new Set(members.map(row => row.memberId)), [members]);
  const remaining = selected.filter(member => !present.has(member));
  const openSeeds = useMemo(() => candidates.candidateSeeds.filter(seed => !present.has(seed.id)), [candidates.candidateSeeds, present]);

  const keys = useMemo(() => [...members.map(memberKey), ...openSeeds.map(candidateAvatarKey)], [members, openSeeds]);
  const avatars = useAvatars(ports?.avatar, keys);
  const groupAvatar = useAvatar(ports?.avatar, avatarKey({ kind: 'group', conversationId: id }));

  const panelMembers = useMemo<readonly PanelMember[]>(() => members.map(row => ({
    id: row.memberId,
    label: row.displayName || row.memberId,
    typeLabel: row.kind === 'agent' ? 'Agent' : '成员',
    avatar: avatarOf(row.kind, row.memberId, row.displayName || row.memberId, avatars.get(memberKey(row))),
    subject: memberSubject(row),
  })), [members, avatars]);
  const candidateRows = useMemo<readonly PanelMember[]>(() => openSeeds.map(seed => ({
    id: seed.id,
    label: seed.name,
    typeLabel: seed.kind === 'agent' ? 'Agent' : '成员',
    avatar: avatarOf(seed.kind, seed.id, seed.name, avatars.get(candidateAvatarKey(seed))),
    subject: null,
  })), [openSeeds, avatars]);

  const add = snapshot.addMember;
  const ownAdd = add.status !== 'idle' && add.groupId === id ? add : null;
  const failedId = ownAdd?.status === 'unknown' ? ownAdd.member : ownAdd?.status === 'rejected' ? stoppedAt : null;
  const failed = ownAdd && failedId && (ownAdd.status === 'unknown' || ownAdd.status === 'rejected')
    ? { id: failedId, notice: ownAdd.message } : null;

  const leaveAdd = (next: 'members' | 'edit') => {
    addView.current = null;
    setView(next);
  };
  const runAdds = async (queue: readonly string[], retryMember?: string) => {
    const scope = addView.current;
    if (!controller || scope === null || addRun.current !== null || controller.getSnapshot().addMember.status === 'pending') return;
    addRun.current = scope;
    try {
      const members = retryMember ? [retryMember, ...queue.filter(member => member !== retryMember)] : queue;
      for (const member of members) {
        setStoppedAt(member);
        const result = member === retryMember ? await controller.retryAddMember() : await controller.addMember(id, member);
        if (addView.current !== scope || !result) return;
        setSelected(current => current.filter(row => row !== member));
      }
      setStoppedAt(null);
      leaveAdd('members');
    } finally {
      addRun.current = null;
    }
  };

  const model: GroupPanelModel = {
    id,
    view,
    title: shownTitle,
    titleDraft: draft ?? shownTitle,
    avatar: { kind: 'group', name: shownTitle, image: groupAvatar.image, members: [] },
    status: !controller ? 'error' : !entry || (entry.status === 'loading' && !detail) ? 'loading'
      : entry.status === 'error' && !detail ? 'error' : 'ready',
    error: !controller ? '暂时读不到群成员。' : entry?.status === 'error' ? entry.message : null,
    members: panelMembers,
    titleWrite: { busy: title.state.phase === 'busy', unknown: title.state.phase === 'unknown', error: title.state.error },
    add: {
      busy: ownAdd?.status === 'pending',
      status: candidates.candidateStatus === 'ready' || candidateRows.length > 0 ? 'ready' : candidates.candidateStatus,
      error: candidates.candidateError,
      candidates: candidateRows,
      selected: remaining,
      failed,
    },
  };

  const edit = title.edit;
  const actions: GroupPanelActions = {
    onClose: () => { addView.current = null; openPanel(null); },
    onBack: () => { leaveAdd('members'); setDraft(null); edit?.clearError(); },
    onRetryRead: controller ? () => { void controller.loadMembers(id); } : undefined,
    onOpenMember: subject => { addView.current = null; openPanel(subject); },
    onEdit: edit ? () => leaveAdd('edit') : undefined,
    onAvatar: input.canChangeAvatar ? () => navigate({ page: 'avatar', subject: { kind: 'group', conversationId: id } }) : undefined,
    onTitleDraft: value => { setDraft(value); edit?.clearError(); },
    onSaveTitle: edit ? () => {
      void edit.save(draft ?? shownTitle, false, report, notify).then(ok => { if (ok) { setDraft(null); setView('members'); } });
    } : undefined,
    onConfirmTitle: edit && title.state.phase === 'unknown' ? () => {
      void edit.save(draft ?? shownTitle, true, report, notify).then(ok => { if (ok) { setDraft(null); setView('members'); } });
    } : undefined,
    onAdd: canAdd ? () => setView('add') : undefined,
    onToggle: (member, checked) => setSelected(current =>
      checked ? [...new Set([...current, member])] : current.filter(row => row !== member)),
    onAddSelected: () => { if (remaining.length > 0 && !failed) void runAdds(remaining); },
    onRetryCandidates: candidates.retry,
    onRetryMember: ownAdd?.status === 'unknown' ? () => { void runAdds(remaining, ownAdd.member); } : undefined,
    onDismissMember: controller && failed ? () => {
      controller.dismissAddMemberState();
      const rest = selected.filter(row => row !== failed.id);
      setSelected(rest);
      setStoppedAt(null);
    } : undefined,
  };
  return { model, actions };
}
