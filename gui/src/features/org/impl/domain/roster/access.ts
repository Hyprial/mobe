import type { OrgDetail } from '../types';

export function membershipRevoked(detail?: OrgDetail): boolean {
  return detail?.identityError === 'MEMBER_REVOKED' || detail?.identityError === 'ORG_ACTION_NOT_AUTHORIZED';
}

export function deniedDetail(detail: OrgDetail, previous?: OrgDetail): OrgDetail | undefined {
  if (membershipRevoked(detail)) {
    return {
      identityError: detail.identityError,
      identityIssue: detail.identityError === 'MEMBER_REVOKED'
        ? detail.identityIssue : '你已无权查看这个组织。请联系组织所有者核对成员状态。',
      people: null, agents: null, machines: null, network: null, spaces: null,
      files: {}, trash: {}, config: null, routes: null, stats: null, updatedAt: detail.updatedAt,
    };
  }
  if (membershipRevoked(previous) && (detail.identityIssue || !detail.rosterScope || !detail.people?.some(person => person.isMe))) {
    return previous;
  }
  return undefined;
}
