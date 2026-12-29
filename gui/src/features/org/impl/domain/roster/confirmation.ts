import { isCanonicalUserUri } from '../../../../../lib/user-address';
import { sameUser } from '../selectors';
import type { OrgDomainSnapshot, OrgPerson } from '../types';

function seat(people: readonly OrgPerson[], personId?: string) {
  const matches = people.filter(person => personId === undefined ? person.isMe : sameUser(person.id, personId));
  const person = matches[0];
  if (matches.length !== 1 || person.sync !== 'synced' || !person.account.trim()
    || people.some(other => other !== person && sameUser(other.account, person.account))) return;
  if (personId === undefined ? person.role !== 'owner' : person.isMe || person.id !== personId || person.role !== 'member') return;
  const uid = person.chatTargetId;
  if (people.some(row => row.chatTargetId !== undefined)) {
    if (!isCanonicalUserUri(uid) || people.some(other => other !== person && other.chatTargetId === uid)) return;
    const account = `user:${person.account}`;
    if (isCanonicalUserUri(account) && account !== uid) return;
  }
  return person;
}

export function rosterAuthority(snapshot: OrgDomainSnapshot, orgId: string, personId?: string) {
  const org = snapshot.orgs?.find(row => row.id === orgId);
  if (!org?.spaceId?.trim() || org.role !== 'owner' || org.lifecycle !== 'active' || org.legacyActive || org.namePending
    || (org.authority && org.authority.syncState !== 'ready') || snapshot.leftOrgs?.includes(orgId)
    || snapshot.orgs?.some(row => row !== org && (row.id === orgId || row.spaceId === org.spaceId))) return null;
  const detail = snapshot.details[orgId];
  const scope = detail?.rosterScope;
  if (!scope?.deviceId.trim() || scope.spaceId !== org.spaceId || !detail.people || detail.identityIssue || detail.identityError
    || detail.pendingRoster || !sameUser(scope.selfOwner, scope.spaceOwner) || detail.network?.selfDeviceId !== scope.deviceId) return null;
  const owner = seat(detail.people);
  if (!owner || !sameUser(owner.account, scope.selfOwner)) return null;
  const devices = detail.machines?.filter(row => row.id === scope.deviceId) ?? [];
  if (devices.length > 1 || (devices.length === 1 && !sameUser(devices[0].ownerLabel, scope.selfOwner))) return null;
  const target = personId === undefined ? undefined : seat(detail.people, personId);
  if (personId !== undefined && !target) return null;
  return { org, detail, owner, target };
}

export function canConfirmRosterChange(before: OrgDomainSnapshot, after: OrgDomainSnapshot, orgId: string, personId?: string): boolean {
  if (before.status !== 'ready' || after.status !== 'ready') return false;
  const prior = rosterAuthority(before, orgId, personId);
  const current = rosterAuthority(after, orgId, personId);
  return !!prior && !!current && prior.org.name === current.org.name && prior.detail !== current.detail
    && prior.detail.rosterScope === current.detail.rosterScope && prior.owner.id === current.owner.id
    && prior.owner.chatTargetId === current.owner.chatTargetId && prior.target?.chatTargetId === current.target?.chatTargetId;
}
