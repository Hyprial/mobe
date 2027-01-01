/*
 * Decision record (PR 1f/F2): which catalog methods each gateway action needs.
 * The live source and the composition ask this one table whether an action
 * would be refused before dispatch (METHOD_NOT_FOUND, WRITE_METHOD_UNVERIFIED,
 * ...), so a flow can notify before it opens a dialog or changes any state.
 * Actions that are not listed need no catalog method (self-started reads) or
 * are not implemented by the live source at all.
 * - Read tabs (PR 1f/F6): a tab built only on a detail read that the catalog
 *   refuses is not rendered. Each tab lists alternative read groups; it is
 *   available when any group is fully callable (成员 shows people from either
 *   orgfs.members or the org.network device directory). A read that was
 *   dispatched and failed is not a refusal and keeps its text.
 * - Unprovided tabs (PR 1f/F6): the live source never supplies 拓扑 or 统计
 *   data, so those tabs are not rendered (nor linked) in the formal build.
 *   A source without `provides` (fixtures, previews) keeps every tab.
 * - GUI rework P3 (2026-12-09, owner #19-#23): the gateway no longer carries sync, repair, publish retry or
 *   OrgFS editing, so their catalog rows and the createEntry special case are gone with them.
 */
import { accessRefusal, type MethodAccess, type MethodRefusal } from '../../../../client';
import type { OrgGuardKey } from '../domain/unwired';
import type { MembershipTarget } from '../domain/membership';
import type { OrgTab } from '../domain/types';

const CATALOG_METHODS: Readonly<Partial<Record<OrgGuardKey, readonly string[]>>> = {
  refresh: ['org.list'],
  verifyMembership: ['org.list', 'org.network', 'orgfs.members'],
  createOrg: ['org.create'],
  renameOrg: ['org.rename'],
  previewDelete: ['org.delete'],
  deleteOrg: ['org.delete'],
  createInvite: ['org.invite'],
  getOrgAddress: ['org.address'],
  joinByLink: ['org.join'],
  previewJoin: ['org.join.preview'],
  confirmJoin: ['org.join.confirm'],
  requestJoin: ['org.request'],
  configureAuthorities: ['org.authority.configure'],
  setRequestPolicy: ['org.request_policy.set'],
  previewLeave: ['org.leave'],
  leaveOrg: ['org.leave'],
  previewRemoveMember: ['org.remove'],
  removeMember: ['org.remove'],
};

const TAB_READS: Readonly<Partial<Record<OrgTab, readonly (readonly string[])[]>>> = {
  members: [['orgfs.members'], ['org.network']],
  machines: [['org.network']],
  files: [['orgfs.spaces', 'orgfs.ls']],
};

const LIVE_UNPROVIDED_TABS: ReadonlySet<OrgTab> = new Set<OrgTab>(['topology', 'stats']);

export function orgTabProvided(tab: OrgTab): boolean {
  return !LIVE_UNPROVIDED_TABS.has(tab);
}

export function orgTabRefusal(
  access: MethodAccess | undefined,
  tab: OrgTab,
): MethodRefusal | null {
  const groups = TAB_READS[tab];
  if (!groups) return null;
  let refusal: MethodRefusal | null = null;
  for (const group of groups) {
    refusal = null;
    for (const method of group) {
      refusal = accessRefusal(access, method);
      if (refusal !== null) break;
    }
    if (refusal === null) return null;
  }
  return refusal;
}

export function orgMethodRefusal(
  access: MethodAccess | undefined,
  method: OrgGuardKey,
  target?: MembershipTarget,
): MethodRefusal | null {
  for (const catalogMethod of CATALOG_METHODS[method] ?? []) {
    const refusal = accessRefusal(access, catalogMethod);
    if (refusal !== null) return refusal;
  }
  if (method === 'verifyMembership' && target?.spaceId) {
    return accessRefusal(access, 'org.network', { org: target.orgId })
      ?? accessRefusal(access, 'orgfs.members', { spaceId: target.spaceId });
  }
  return null;
}
