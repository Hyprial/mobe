import { missingSeat } from './roster/identity';
import type { OrgDomainSnapshot, OrgSummary } from './types';

export interface MembershipTarget {
  readonly orgId: string;
  readonly spaceId?: string | null;
}

export function membershipNotice(org: OrgSummary): string | null {
  const sync = org.authority?.syncState;
  if (sync === 'waiting-for-sync' || sync === 'pending') return '等待组织同步，点击重新读取';
  if (org.lifecycle !== 'active') return '请核对加入结果，点击重新读取';
  return null;
}

export function needsMembershipCheck(snapshot: OrgDomainSnapshot): boolean {
  return snapshot.status === 'ready' && snapshot.orgs !== null &&
    (snapshot.orgs.length === 0 || snapshot.orgs.some(org => membershipNotice(org) !== null));
}

export function sameMembershipSnapshot(before: OrgDomainSnapshot, current: OrgDomainSnapshot, orgId: string): boolean {
  return before.status === current.status && before.orgs === current.orgs && before.leftOrgs === current.leftOrgs
    && before.details[orgId] === current.details[orgId];
}

export function resolveRequestOrg(snapshot: OrgDomainSnapshot, receipt: OrgSummary): OrgSummary | null {
  if (!receipt.spaceId || snapshot.leftOrgs?.includes(receipt.id)) return null;
  const detail = snapshot.details[receipt.id];
  const error = detail?.identityError;
  if (detail?.seatConflict || (detail && !error && missingSeat(detail.people))) return null;
  if (error === 'MEMBER_REVOKED' || error === 'ORG_ACTION_NOT_AUTHORIZED' || error === 'MEMBER_CONFLICT' || error === 'MEMBER_UNKNOWN'
    || error === 'MEMBERSHIP_LEASE_EXPIRED' || error === 'AUTHORITY_PIN_MISMATCH'
    || error === 'ROSTER_INVALID' || error === 'ROSTER_ROLLBACK' || error === 'ROSTER_CHANGED') return null;
  return listedRequestOrg(snapshot.orgs, receipt);
}

export function localMembership(snapshot: OrgDomainSnapshot, spaceId: string | null) {
  if (!spaceId || snapshot.status !== 'ready') return null;
  const row = snapshot.orgs?.find(org => org.id === `group-${spaceId}` && org.spaceId === spaceId
    && org.role && !org.namePending && !org.legacyActive && !membershipNotice(org));
  if (!row) return null;
  return resolveRequestOrg(snapshot, row) ? { name: row.name } : { name: null };
}

export function listedRequestOrg(orgs: readonly OrgSummary[] | null, receipt: OrgSummary): OrgSummary | null {
  const candidates = orgs?.filter(org => org.id === receipt.id || org.spaceId === receipt.spaceId) ?? [];
  if (candidates.length === 0) return receipt.namePending && receipt.lifecycle === 'unknown' ? receipt : null;
  const [listed] = candidates;
  if (candidates.length !== 1 || listed.id !== receipt.id || listed.spaceId !== receipt.spaceId
    || listed.legacyActive || membershipNotice(listed) || !listed.role) return null;
  return listed;
}
