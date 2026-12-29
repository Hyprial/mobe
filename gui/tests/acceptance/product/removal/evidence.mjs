import assert from 'node:assert/strict';
import { assertRoster } from '../roster/observations.mjs';

export function isOriginalSeat(items, group, actor) {
  const row = items?.[0];
  return items?.length === 1 && Boolean(group.join) && row?.joinId === group.join &&
    row.account === 'user:' + actor.account && row.organization === group.org &&
    row.conversationId === group.id && row.available === true && row.phase === 'member';
}

export function disambiguated(a, b) {
  return a.account !== b.account && a.device !== b.device &&
    Boolean(a.displayName) && a.displayName === b.displayName;
}

export function checkedRoster(reply, spaceId, accounts) {
  assert.ok(reply && !reply.identityError);
  assertRoster(reply.members, spaceId, accounts);
}

export function matchesConfirmation(params, org, target, operation) {
  return params?.org === org && Object.keys(params).length === 5 &&
    params.user === 'user:' + target.account && params.confirmed === true &&
    Boolean(operation) && params.operationId === operation && params.deviceIds?.length === 1 &&
    params.deviceIds[0] === target.device;
}

export function isDenied(info, id) {
  return info.code === 'CONVERSATION_NOT_MEMBER' && info.data?.conversationId === id && info.data.reason === 'removed';
}

export function failure(error) {
  try {
    const info = JSON.parse(error.message);
    if (typeof info?.code === 'string') return info;
  } catch (invalid) {
    if (!(invalid instanceof SyntaxError)) throw invalid;
  }
  return { code: 'UNVERIFIED' };
}

export function withdrawn(code, expires, now) {
  return code === 'INVITE_WITHDRAWN' && expires > now;
}

export function canPreview(lab, observer, login, orgs) {
  return ['root', 'account', 'device'].every(key => Boolean(observer[key]) &&
    lab.peers.every(peer => peer[key] !== observer[key])) &&
    login?.authenticated === true && login.deviceReady === true && !login.loginExpired &&
    login.owner === observer.account && Array.isArray(orgs) &&
    !orgs.some(row => row.org === lab.org || row.spaceId === lab.spaceId);
}

export function validIssue(lab, row, version, now) {
  return row?.org === lab.org && row.spaceId === lab.spaceId && Date.parse(row.expiresAt) > now &&
    typeof row.link === 'string' && row.link === row.deepLink &&
    row.link.startsWith('mobe://join#v' + version + '.') && row.link.length > 'mobe://join#v3.'.length;
}

export function validPreview(lab, row, expires, now, prior) {
  return row?.spaceId === lab.spaceId && row.name === lab.name && Number.isSafeInteger(row.expiresAtMs) &&
    now < row.expiresAtMs && row.expiresAtMs <= expires && typeof row.operationId === 'string' &&
    row.operationId.length > 0 && row.operationId !== prior;
}

export async function observeRecovery(label, read, block) {
  try {
    return await read();
  } catch (error) {
    if (error.name !== 'Error') throw error;
    const { code } = failure(error);
    if (['SERVICE_UNAVAILABLE', 'AUTHORITY_UNREACHABLE', 'DAEMON_NOT_READY', 'MEMBERSHIP_SIDECAR_TIMEOUT'].includes(code) ||
        /^IPC [a-z.]+ (timed out|closed before (connect|response))$/.test(error.message) ||
        ['EPIPE', 'ECONNRESET', 'ECONNREFUSED'].includes(error.code)) {
      block('recovery', label + ' unavailable');
      return;
    }
    if (['CONVERSATION_NOT_MEMBER', 'MEMBER_REVOKED', 'ORG_ACTION_NOT_AUTHORIZED',
      'CONVERSATION_NOT_FOUND', 'PERMISSION_DENIED'].includes(code)) assert.fail(label + ' refused ' + code);
    throw error;
  }
}
