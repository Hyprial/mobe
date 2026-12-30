import type { GuiCapabilities } from '../../../../../app/capabilities';
import { isCanonicalUserUri } from '../../../../../lib/user-address';
import type { GroupAdminController, GroupCreateMutationState, GroupDetail } from '../../../../chat-channels';
import type { OrgDomainSnapshot } from '../../../../org';
import type { GroupCandidateSeed } from '../new-view-model';

export interface ConfirmedGroup {
  readonly owner?: string;
  readonly scope: string;
  readonly title: string;
  readonly orgName?: string;
  readonly selected: readonly GroupCandidateSeed[];
  readonly local: readonly string[];
}

interface CreatedGroup {
  readonly id: string;
  readonly message: string;
}

function creationState() {
  const listeners = new Set<() => void>();
  const reminders = new Map<string, CreatedGroup>();
  return {
    pending: undefined as { plan: ConfirmedGroup; key: string } | undefined,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    read: (scope: string) => reminders.get(scope),
    remember(scope: string, created?: CreatedGroup) {
      if (created) reminders.set(scope, created);
      else reminders.delete(scope);
      listeners.forEach(listener => listener());
    },
  };
}

const attempts = new WeakMap<GroupAdminController, ReturnType<typeof creationState>>();

export function creationFor(controller: GroupAdminController) {
  let saved = attempts.get(controller);
  if (!saved) {
    saved = creationState();
    attempts.set(controller, saved);
  }
  return saved;
}

export function rememberCreation(controller: GroupAdminController, plan: ConfirmedGroup) {
  const state = controller.getSnapshot().create;
  if (state.status === 'pending') creationFor(controller).pending = { plan, key: state.idempotencyKey };
}

export function originalCreation(controller: GroupAdminController | null, state: GroupCreateMutationState, scope: string) {
  const saved = controller && attempts.get(controller)?.pending;
  if (!saved || state.status !== 'unknown' || state.idempotencyKey !== saved.key) return null;
  const { plan } = saved;
  return plan.scope === scope && plan.title === state.title && plan.local.length === state.members.length
    && plan.local.every((id, i) => state.members[i] === id) ? plan : null;
}

export function verifiedSeat(snapshot: OrgDomainSnapshot, orgId: string | null, actor: string | undefined, id: string) {
  if (snapshot.status !== 'ready') return;
  return rosterSeat(snapshot, orgId, actor, id);
}

export function matchesRoster(
  snapshot: OrgDomainSnapshot, orgId: string | null, actor: string | undefined, people: readonly GroupCandidateSeed[],
) {
  return people.every(row => row.seat && rosterSeat(snapshot, orgId, actor, row.id) === row.seat);
}

function rosterSeat(snapshot: OrgDomainSnapshot, orgId: string | null, actor: string | undefined, id: string) {
  if (!orgId || !actor) return;
  const org = snapshot.orgs?.find(row => row.id === orgId);
  if (org?.role !== 'owner' || !org.authorityDevice || org.lifecycle !== 'active') return;
  const people = snapshot.details[orgId]?.people ?? [];
  const self = people.filter(person => person.isMe);
  const target = people.filter(person => person.id === id);
  if (self.length !== 1 || target.length !== 1) return;
  const [owner] = self;
  const [member] = target;
  if ((owner.id !== actor && owner.chatTargetId !== actor) || owner.role !== 'owner' || member.isMe
    || owner.sync !== 'synced' || member.sync !== 'synced' || owner.id === id
    || !isCanonicalUserUri(owner.chatTargetId) || !isCanonicalUserUri(member.chatTargetId)
    || owner.chatTargetId === member.chatTargetId || id !== 'user:' + member.account.replace(/^user:/, '')) return;
  return JSON.stringify([org.spaceId, owner.id, owner.chatTargetId, member.chatTargetId]);
}

export function sameSelection(plan: ConfirmedGroup, candidates: readonly GroupCandidateSeed[], refreshing = false) {
  return plan.selected.every(row => {
    if (row.kind === 'user' && refreshing) return true;
    return candidates.some(candidate => candidate.id === row.id && candidate.kind === row.kind
      && candidate.reference === row.reference && !candidate.blocked && candidate.seat === row.seat);
  });
}

export async function agentsAvailable(capabilities: GuiCapabilities, plan: ConfirmedGroup) {
  if (!plan.local.length) return true;
  const targets = await capabilities.chatTargets?.('agent');
  const directory = await capabilities.agents?.list?.();
  return plan.local.every(id => targets?.some(target => target.deliverable && target.agentId === id
    && target.targetKind === 'agent' && (!directory || directory.some(row => row.agentId === id && row.uri === target.targetUri))));
}

export function selectionLabel(row: GroupCandidateSeed) {
  return row.kind === 'user' ? `${row.name} @${row.id.slice(5)}` : `${row.name} · Agent`;
}

export function unfinished(people: readonly GroupCandidateSeed[]) {
  const names = people.map(selectionLabel).join('、');
  return `群聊已创建。成员资格或管理权限发生变化，已停止添加。${names ? `请在原群核对：${names}。` : '请在原群核对成员名单。'}`;
}

export function sameRoot(detail: GroupDetail, id: string, owner: string) {
  return /^g\.[a-z2-7]{26}$/.test(id) && detail.conversationId === id
    && (!('groupId' in detail) || detail.groupId === id) && detail.createdBy === owner;
}

export async function addToCreatedGroup(
  controller: GroupAdminController, plan: ConfirmedGroup, root: GroupDetail, owner: string,
  current: () => boolean, refresh: () => Promise<boolean>,
) {
  const people = plan.selected.filter(row => row.kind === 'user');
  const id = root.conversationId;
  const expected = [owner, ...plan.local];
  const conflict = (members: GroupDetail['members'], from: number) => people.slice(from).some(person =>
    members.some(row => row.memberId === person.id || (person.reference && row.address === person.reference)));
  if (conflict(root.members, 0)) return unfinished(people);
  const valid = (detail: GroupDetail | null) => detail && sameRoot(detail, id, owner) && detail.self === owner
    && detail.canManageMembers === true && detail.members.some(row => row.memberId === owner && row.manager)
    && expected.every(member => detail.members.some(row => row.memberId === member));
  let submitted = 0;
  let conflicted = false;
  const observe = () => {
    const group = controller.getSnapshot().groups[id];
    if (group?.status === 'ready' && conflict(group.detail.members, submitted)) conflicted = true;
  };
  const reads = controller.observeMemberReads(id, members => {
    if (conflict(members, submitted)) conflicted = true;
  });
  const unsubscribe = controller.subscribe(observe);
  try {
    observe();
    if (conflicted) return unfinished(people);
    for (const [index, person] of people.entries()) {
      const pending = people.slice(index).map(selectionLabel);
      const ready = await refresh();
      if (!current() || conflicted) return unfinished(people.slice(index));
      const before = ready ? await controller.loadMembers(id) : null;
      if (!current() || conflicted || reads.pending()) return unfinished(people.slice(index));
      if (!person.reference || !before || !valid(before) || conflict(before.members, index)) {
        return `群聊已创建。无法确认以下成员的添加条件，请到群内管理成员核对：${pending.join('、')}。`;
      }
      submitted = index + 1;
      const reply = await controller.addMember(id, person.reference, { id: person.id, name: person.name });
      const included = reply?.conversationId === id && reply.members.some(row => row.memberId === person.id);
      if (!included || !reply?.entryId) {
        const verifying = controller.getSnapshot().addMembers[id]?.status === 'unknown';
        const reason = included && reply?.entryId === null ? '已在群里，本次没有重复添加'
          : verifying || reply !== null ? '添加结果未知' : '未能添加';
        const rest = pending.length > 1 ? `尚未提交：${pending.slice(1).join('、')}。` : '';
        if (!verifying && current()) await controller.loadMembers(id);
        return `群聊已创建。${pending[0]} ${reason}。${rest}请到群内管理成员核对。`;
      }
      expected.push(person.id);
      if (!current() || conflicted || conflict(reply.members, index + 1)) return unfinished(people.slice(index + 1));
    }
    const after = await controller.loadMembers(id);
    return current() && valid(after) ? undefined : '群聊已创建。请到群内管理成员核对最新名单。';
  } finally {
    reads.stop();
    unsubscribe();
  }
}
