import { DomainError, HttpError, TransportError } from '../../../../../client';
import type { OrgfsMembersResult } from '../../../../../client/generated/types';
import type { OrgfsRequestApi } from '../../api/orgfs-request-api';
import { ORG_COPY, ORG_FAILURE_REASONS } from '../copy';
import type { OrgDetail } from '../types';

const IDENTITY_FAILURES: Record<NonNullable<OrgfsMembersResult['identityError']>, string> = {
  AUTHORITY_UNREACHABLE: '未能从组织管理设备获取身份名册。请确认管理设备在线并稍后重试。',
  MEMBERSHIP_LEASE_EXPIRED: '成员身份凭据已过期。请等待设备自动续期后重试。',
  MEMBERSHIP_SIDECAR_TIMEOUT: '读取成员身份超时。请检查本机网络后重试。',
  MEMBERSHIP_NOT_INITIALIZED: '组织网络尚未就绪。请稍后重试。',
  FORWARD_PROTOCOL: '本机网络组件通信异常。请检查服务状态后重试。',
  AUTHORITY_PIN_MISMATCH: '管理设备与已绑定的设备不一致。请联系组织所有者核对。',
  MEMBER_REVOKED: '管理设备未接受当前成员资格。请联系组织所有者核对成员状态。',
  MEMBER_CONFLICT: '成员身份记录不一致。请联系组织所有者核对。',
  MEMBER_UNKNOWN: `管理设备未找到匹配的成员身份。${ORG_COPY.memberVerification}`,
  PEER_UPGRADE_REQUIRED: '双方设备的协议版本不兼容。请更新客户端后重试。',
  ROSTER_ROLLBACK: '身份名册版本不一致。可等待同步或手动重新读取。',
  ROSTER_CHANGED: '核验期间成员列表已变化。请重新读取。',
  ROSTER_INVALID: '身份名册未通过本机校验。请稍后重试或联系组织所有者。',
  ROSTER_UNAVAILABLE: '暂时无法获取身份名册。请稍后重试。',
};

export function identityMessage(code: OrgfsMembersResult['identityError']): string | undefined {
  if (!code) return undefined;
  return Object.hasOwn(IDENTITY_FAILURES, code) ? IDENTITY_FAILURES[code] : IDENTITY_FAILURES.ROSTER_UNAVAILABLE;
}

export function identityFailure(error: unknown): string {
  if (error instanceof DomainError) {
    if (Object.hasOwn(IDENTITY_FAILURES, error.code)) {
      return IDENTITY_FAILURES[error.code as keyof typeof IDENTITY_FAILURES];
    }
    if (error.code.endsWith('_TIMEOUT')) return IDENTITY_FAILURES.MEMBERSHIP_SIDECAR_TIMEOUT;
    return ORG_FAILURE_REASONS[error.code] ?? '后台未能读取成员列表。请稍后重试。';
  }
  if (error instanceof TransportError) {
    if (error.kind === 'timeout' || error.kind === 'budget-exhausted') return IDENTITY_FAILURES.MEMBERSHIP_SIDECAR_TIMEOUT;
    return ORG_COPY.transportReasons[error.kind];
  }
  if (error instanceof HttpError) return ORG_COPY.httpFailed(error.status);
  return '无法解析成员列表。请重新读取或检查客户端版本。';
}

export function temporaryRosterFailure(read: PromiseSettledResult<Awaited<ReturnType<OrgfsRequestApi['members']>> | null>): boolean {
  if (read.status === 'rejected') {
    const error = read.reason;
    if (error instanceof TransportError) return ['network', 'timeout', 'budget-exhausted'].includes(error.kind);
    if (error instanceof HttpError) return [502, 503, 504].includes(error.status);
    if (!(error instanceof DomainError)) return false;
  }
  const code = read.status === 'fulfilled' ? read.value?.identityError : read.reason.code;
  return ['SERVICE_UNAVAILABLE', 'AUTHORITY_UNREACHABLE', 'MEMBERSHIP_SIDECAR_TIMEOUT', 'IPC_TIMEOUT',
    'ROSTER_UNAVAILABLE', 'ROSTER_ROLLBACK'].includes(code);
}

export function sameRosterScope(prior: OrgDetail['rosterScope'], current: OrgDetail['rosterScope']): boolean {
  return !!prior && !!current && prior.spaceId === current.spaceId && prior.spaceOwner === current.spaceOwner
    && prior.selfOwner === current.selfOwner && prior.deviceId === current.deviceId;
}

export function missingSeat(people: OrgDetail['people']): string | undefined {
  return people && people.filter(person => person.isMe).length !== 1
    ? `未能确认你在本组织的成员身份。${ORG_COPY.memberVerification}` : undefined;
}

export function accessDenied(error: unknown): boolean {
  if (error instanceof HttpError) return error.status === 401 || error.status === 403;
  return error instanceof DomainError && ['MEMBER_REVOKED', 'MEMBERSHIP_LEASE_EXPIRED', 'MEMBER_CONFLICT'].includes(error.code);
}
