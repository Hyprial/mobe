import type { OrgNetworkResult } from '../../../../../client/generated/types';
import { isCanonicalUserUri } from '../../../../../lib/user-address';
import { sameUser } from '../selectors';
import type { OrgAgentRecord, OrgDetail, OrgDomainSnapshot, OrgPerson } from '../types';
import { missingSeat, sameRosterScope } from './identity';

export function membershipRevoked(detail?: OrgDetail): boolean {
  return detail?.identityError === 'MEMBER_REVOKED' || detail?.identityError === 'ORG_ACTION_NOT_AUTHORIZED';
}

export function canDeleteSubOrg(snapshot: OrgDomainSnapshot, id: string, name: string): boolean {
  const matches = snapshot.orgs?.filter(org => org.id === id);
  if (matches?.length !== 1) return false;
  const [child] = matches;
  return !!child.parentId && child.name === name && child.role === 'owner'
    && !snapshot.leftOrgs?.includes(id) && !snapshot.details[id]?.identityIssue
    && !snapshot.details[id]?.seatConflict
    && !membershipRevoked(snapshot.details[id]) && !membershipRevoked(snapshot.details[child.parentId]);
}

type Listing = Pick<OrgDomainSnapshot, 'orgs' | 'leftOrgs'>;
type RosterRead = { detail: OrgDetail; network?: OrgNetworkResult | null };

interface Refusal {
  readonly detail: OrgDetail;
  readonly scope: OrgDetail['rosterScope'];
  readonly spaceId: string | null | undefined;
  readonly uid: string | undefined;
}

function redacted(detail: OrgDetail, seatConflict: boolean, presentationRoster?: readonly OrgPerson[]): OrgDetail {
  return {
    seatConflict,
    identityError: detail.identityError,
    identityIssue: detail.identityError === 'ORG_ACTION_NOT_AUTHORIZED'
      ? '你已无权查看这个组织。请联系组织所有者核对成员状态。' : detail.identityIssue,
    people: null, presentationRoster, agents: null, machines: null, network: null, spaces: null,
    files: {}, trash: {}, config: null, routes: null, stats: null, updatedAt: detail.updatedAt,
  };
}

function restored(id: string, { detail, network }: RosterRead, prior: Refusal, listing: Listing) {
  const scope = detail.rosterScope;
  if (!scope || detail.identityIssue || detail.identityError || listing.leftOrgs?.includes(id)) return false;
  if (prior.spaceId && scope.spaceId !== prior.spaceId) return false;
  if (prior.scope && !sameRosterScope(prior.scope, scope)) return false;
  const matches = listing.orgs?.filter(org => org.id === id || org.spaceId === scope.spaceId);
  if (matches?.length !== 1) return false;
  const [org] = matches;
  if (org.id !== id || org.spaceId !== scope.spaceId || !org.role || org.lifecycle !== 'active'
    || org.legacyActive || (org.authority && org.authority.syncState !== 'ready')) return false;
  if (!network?.orgs?.includes(id) || network.unavailableOrgs?.some(row => row.org === id)
    || network.dataProblems?.some(row => row.org === id)) return false;
  const devices = detail.network?.devices?.filter(device => device.id === scope.deviceId);
  if (devices?.length !== 1 || !devices[0].current || !sameUser(devices[0].owner, scope.selfOwner)) return false;
  const seats = detail.people?.filter(person => person.isMe);
  if (seats?.length !== 1) return false;
  const uid = seats[0].chatTargetId;
  if (!isCanonicalUserUri(uid) || (prior.uid && prior.uid !== uid)) return false;
  const owner = `user:${seats[0].account}`;
  return (!isCanonicalUserUri(owner) || owner === uid) && detail.people?.filter(person => person.chatTargetId === uid).length === 1;
}

export function createRosterAccess(agents: Map<string, readonly OrgAgentRecord[] | null>) {
  const refused = new Map<string, Refusal>();

  function deniedDetail(id: string, read: RosterRead, previous: OrgDetail | undefined, listing: Listing) {
    const { detail } = read;
    const prior = refused.get(id);
    if (prior && membershipRevoked(prior.detail) && !restored(id, read, prior, listing)) return prior.detail;
    const seatConflict = detail.seatConflict ?? (detail.identityError || !detail.people
      ? prior?.detail.seatConflict : Boolean(missingSeat(detail.people)));
    if (membershipRevoked(detail) || seatConflict || (prior && (detail.identityIssue || !detail.people))) {
      const scope = prior?.scope ?? previous?.rosterScope ?? detail.rosterScope;
      const people = previous?.previousRoster ?? previous?.people;
      const presentationRoster = people ?? detail.people ?? undefined;
      const clean = redacted(detail, Boolean(seatConflict), presentationRoster);
      refused.set(id, {
        detail: clean, scope,
        spaceId: prior?.spaceId ?? scope?.spaceId ?? listing.orgs?.find(org => org.id === id)?.spaceId,
        uid: prior?.uid ?? people?.find(person => person.isMe)?.chatTargetId,
      });
      return clean;
    }
    refused.delete(id);
    return undefined;
  }

  function visible(state: OrgDomainSnapshot): OrgDomainSnapshot {
    if (!refused.size) return state;
    const details = { ...state.details };
    const directory = { ...state.orgAgentDirectory };
    const status = { ...state.orgAgentDirectoryStatus };
    for (const [id, refusal] of refused) {
      agents.delete(id);
      delete directory[id];
      delete status[id];
      if (state.orgs?.some(org => org.id === id)) details[id] = refusal.detail;
    }
    const agentOrgs = state.agentOrgs && { ...state.agentOrgs };
    if (agentOrgs) {
      for (const [agent, ids] of Object.entries(agentOrgs)) {
        const allowed = ids.filter(id => !refused.has(id));
        if (ids.length && !allowed.length) delete agentOrgs[agent];
        else if (allowed.length !== ids.length) agentOrgs[agent] = allowed;
      }
    }
    return { ...state, details, agentOrgs, orgAgentDirectory: directory, orgAgentDirectoryStatus: status };
  }

  return { deniedDetail, visible };
}
