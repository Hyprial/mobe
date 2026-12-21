import type { OrgDomainSnapshot, OrgSummary } from './types';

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
