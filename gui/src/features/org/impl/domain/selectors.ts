import { isCanonicalUserUri } from '../../../../lib/user-address';
import { ORG_COPY } from './copy';
import type {
  OrgDetail,
  OrgDomainSnapshot,
  OrgPerson,
  OrgSpace,
  OrgSummary,
  ReceivedInvite,
} from './types';

/** 工作组织按名称排序。 */
export function sortOrgs(orgs: readonly OrgSummary[]): readonly OrgSummary[] {
  return orgs
    .filter((org) => org.kind === 'work')
    .slice()
    .sort((a, b) => a.name.localeCompare(b.name));
}

/** 还要本机处理的邀请：不含数据源标为已跳过的；未知时为 null。计数、提醒与登录后确认都用它。 */
export function pendingInvites(snapshot: OrgDomainSnapshot): readonly ReceivedInvite[] | null {
  return snapshot.receivedInvites?.filter((invite) => !invite.skipReason) ?? null;
}

export function hasMemberRoster(snapshot: OrgDomainSnapshot, id: string | undefined): boolean {
  if (!id || snapshot.status !== 'ready' || !findOrg(snapshot, id)) return false;
  return Array.isArray(snapshot.details[id]?.people);
}

export function orgDisplayName(org: OrgSummary): string {
  return org.name;
}

export function findOrg(
  snapshot: OrgDomainSnapshot,
  orgId: string | null | undefined,
): OrgSummary | null {
  if (!orgId || !snapshot.orgs) {
    return null;
  }
  return snapshot.orgs.find((org) => org.id === orgId) ?? null;
}

/** 组织树的一行：`depth` 为相对已加入的最上层祖先的层级。 */
export interface OrgTreeRow {
  readonly org: OrgSummary;
  readonly depth: number;
}

/**
 * 按 org.list 顺序排成树：子组织紧跟在上级之后并缩进；上级不在列表中（未加入）的行
 * 当作根。parentId 成环时每行仍只出现一次。
 */
export function orgTree(orgs: readonly OrgSummary[]): readonly OrgTreeRow[] {
  const listed = new Set(orgs.map((org) => org.id));
  const rows: OrgTreeRow[] = [];
  const placed = new Set<string>();
  const visit = (org: OrgSummary, depth: number): void => {
    if (placed.has(org.id)) return;
    placed.add(org.id);
    rows.push({ org, depth });
    for (const child of orgs) {
      if (child.parentId === org.id) visit(child, depth + 1);
    }
  };
  for (const org of orgs) {
    if (org.parentId === null || !listed.has(org.parentId)) visit(org, 0);
  }
  for (const org of orgs) visit(org, 0);
  return rows;
}

/** 直接子组织（只含本机已加入的），保持 org.list 顺序。 */
export function childOrgs(orgs: readonly OrgSummary[], orgId: string): readonly OrgSummary[] {
  return orgs.filter((org) => org.parentId === orgId);
}

/** 沿 parentId 向上找到已加入的最上层组织；orgId 不在列表中时为 null。 */
export function rootOf(orgs: readonly OrgSummary[], orgId: string): OrgSummary | null {
  const byId = new Map(orgs.map((org) => [org.id, org]));
  let current = byId.get(orgId) ?? null;
  const seen = new Set<string>();
  while (current !== null && current.parentId !== null && !seen.has(current.id)) {
    seen.add(current.id);
    const parent = byId.get(current.parentId);
    if (parent === undefined) break;
    current = parent;
  }
  return current;
}

/**
 * 生效的“当前查看的组织”：外壳的选择在列表中时用它；否则用 daemon 当前组织
 * （snapshot.currentOrgId），它也不在列表中时取第一行；没有组织时为 null。
 */
export function resolveViewedOrgId(
  shellCurrentOrgId: string | null,
  snapshot: OrgDomainSnapshot,
): string | null {
  const orgs = snapshot.orgs ?? [];
  const listed = (id: string | null): id is string =>
    id !== null && orgs.some((org) => org.id === id);
  if (listed(shellCurrentOrgId)) return shellCurrentOrgId;
  if (listed(snapshot.currentOrgId)) return snapshot.currentOrgId;
  return orgs[0]?.id ?? null;
}

export function orgDetail(
  snapshot: OrgDomainSnapshot,
  orgId: string | null | undefined,
): OrgDetail | null {
  if (!orgId) {
    return null;
  }
  return snapshot.details[orgId] ?? null;
}

export interface OrgPermissions {
  readonly invite: boolean;
  readonly removeMember: boolean;
  readonly configure: boolean;
  readonly rename: boolean;
  readonly leave: boolean;
  readonly leaveBlockedReason: string | null;
  readonly deleteOrg: boolean;
  readonly adopt: boolean;
}

/**
 * 按钮可见性。角色与 authority 标记来自后端，GUI 只据此决定显示，不在本地推断权限。
 */
export function orgPermissions(
  org: OrgSummary | null,
  snapshot: OrgDomainSnapshot,
): OrgPermissions {
  const work = org?.kind === 'work';
  const owner = org?.role === 'owner';
  return {
    invite: work && owner,
    removeMember: work && owner,
    configure: work && owner,
    rename: work && owner,
    leave: work,
    leaveBlockedReason: work && org?.authorityDevice ? ORG_COPY.authorityCannotLeave : null,
    deleteOrg: work && owner,
    adopt: snapshot.nodeOwner,
  };
}

/** 空间写操作的禁用原因；null 表示可写。 */
export function spaceWriteBlock(space: OrgSpace | null): string | null {
  if (!space) {
    return ORG_COPY.spaceUnknownReason;
  }
  if (space.health === 'unknown') {
    return ORG_COPY.spaceUnknownReason;
  }
  if (space.health === 'history-anomaly') {
    return ORG_COPY.historyAnomalyReason;
  }
  if (!space.writable) {
    return ORG_COPY.noWriteReason;
  }
  return null;
}

export function countLabel(items: readonly unknown[] | null): string {
  return items === null ? ORG_COPY.unknown : String(items.length);
}

/**
 * `orgfs.members` 与 `org.network` 对 owner 的写法可能是 `user:x` 或 `x`；
 * 只做这一层前缀归一，不推断其他身份。
 */
export function sameUser(left: string, right: string | null | undefined): boolean {
  if (right === null || right === undefined) return false;
  const bare = (value: string) =>
    value.startsWith('user:') ? value.slice('user:'.length) : value;
  return bare(left) === bare(right);
}

/** 成员页显示名/账号去掉 `user:` 前缀；id 保留原始 URI 供后端动作使用。 */
function displayUser(value: string): string {
  return value.startsWith('user:') ? value.slice('user:'.length) : value;
}

/**
 * 把 orgfs.members 映射为成员页的人列表；读不到成员、无法确定 space owner，
 * 或无法确定 self owner（org.network 失败/self.owner 缺失）时返回 null。
 * 后两种情况会让 isMe 和 machineIds 变成未知，不能伪装成“不是我/没有机器”，
 * 因此整份成员列表保持 UnknownBlock。已知 Agent 归属按 owner 关联到成员。
 */
export function peopleFromMembers(input: {
  readonly members: readonly { readonly user: string; readonly uidRef?: string }[] | null;
  readonly spaceOwner: string | null;
  readonly devices: readonly { readonly deviceId: string; readonly owner: string }[];
  readonly selfOwner: string | null | undefined;
  readonly agents?: readonly { readonly id: string; readonly ownerLabel: string }[] | null;
}): OrgPerson[] | null {
  if (
    input.members === null ||
    input.spaceOwner === null ||
    input.selfOwner === null ||
    input.selfOwner === undefined
  ) {
    return null;
  }
  return input.members.map((member) => ({
    id: member.user,
    ...(isCanonicalUserUri(`user:${member.uidRef}`) ? { chatTargetId: `user:${member.uidRef}` } : {}),
    displayName: displayUser(member.user),
    account: displayUser(member.user),
    role: sameUser(member.user, input.spaceOwner) ? 'owner' : 'member',
    source: 'orgfs',
    sync: 'synced',
    isMe: sameUser(member.user, input.selfOwner),
    machineIds: input.devices
      .filter((device) => sameUser(device.owner, member.user))
      .map((device) => device.deviceId),
    agentIds: (input.agents ?? [])
      .filter((agent) => sameUser(agent.ownerLabel, member.user))
      .map((agent) => agent.id),
  }));
}
