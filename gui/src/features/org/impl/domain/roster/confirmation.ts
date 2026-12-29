import type { OrgDomainSnapshot, OrgPerson } from '../types';

function seat(people: readonly OrgPerson[], personId?: string) {
  const matches = people.filter(person => personId === undefined ? person.isMe : person.id === personId && !person.isMe);
  return matches.length === 1 ? matches[0] : undefined;
}

function unchanged(before?: OrgPerson, after?: OrgPerson) {
  return !!before && !!after && before.id === after.id && before.chatTargetId === after.chatTargetId && before.role === after.role;
}

export function canConfirmRosterChange(before: OrgDomainSnapshot, after: OrgDomainSnapshot, orgId: string, personId?: string): boolean {
  const original = before.orgs?.find(org => org.id === orgId);
  const current = after.orgs?.find(org => org.id === orgId);
  if (before.status !== 'ready' || after.status !== 'ready' || original?.role !== 'owner' || current?.role !== 'owner'
    || current.lifecycle !== 'active' || current.legacyActive || current.namePending
    || (current.authority && current.authority.syncState !== 'ready')
    || current.spaceId !== original.spaceId || current.name !== original.name) return false;
  const prior = before.details[orgId];
  const detail = after.details[orgId];
  if (!prior?.people || !detail?.people || prior === detail || prior.identityIssue || detail.identityIssue
    || prior.rosterScope !== detail.rosterScope || !unchanged(seat(prior.people), seat(detail.people))) return false;
  return personId === undefined || unchanged(seat(prior.people, personId), seat(detail.people, personId));
}
