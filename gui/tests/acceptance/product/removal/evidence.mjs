import assert from 'node:assert/strict';
import { assertRoster, targetsRoster } from '../roster/observations.mjs';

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

export function organizationSignals(lab, orgs, reply) {
  const known = Array.isArray(orgs) && orgs.every(row => typeof row?.org === 'string' && row.org.length > 0
    && typeof row.state === 'string' && row.state.length > 0);
  const scoped = known ? orgs.filter(row => row.org === lab.org || row.spaceId === lab.spaceId) : [];
  const rows = reply?.members;
  const refused = !!reply && Object.hasOwn(reply, 'refusal');
  const validRows = Array.isArray(rows) && rows.every(row => row?.space_id === lab.spaceId &&
    lab.peers.some(peer => row.user === 'user:' + peer.account)) && new Set(rows.map(row => row.user)).size === rows.length;
  const active = scoped.some(row => row.state === 'active' || row.state === 'legacy-active');
  const exact = scoped.length === 1 && scoped[0].org === lab.org && scoped[0].spaceId === lab.spaceId;
  return {
    active,
    scopeConfirmed: known && (scoped.length === 0 || (exact && active)),
    reportedRevoked: refused ? reply.refusal === 'MEMBER_REVOKED' && !Object.hasOwn(reply, 'members')
      && !Object.hasOwn(reply, 'identityError') : reply?.identityError === 'MEMBER_REVOKED',
    unverifiedRows: validRows && rows.length > 0 && rows.every(row => !Object.hasOwn(row, 'uidRef')),
    verifiedIdentity: validRows && rows.some(row => Object.hasOwn(row, 'uidRef')),
    emptyRoster: validRows && rows.length === 0,
    refused: refused && !Object.hasOwn(reply, 'members'),
  };
}

export function organizationDecision(signals, windowsConfirmed) {
  if (signals.verifiedIdentity) return 'FAIL';
  if (windowsConfirmed !== true || !signals.scopeConfirmed || !signals.reportedRevoked) return 'BLOCKED';
  return signals.unverifiedRows || signals.emptyRoster || signals.refused ? 'PASS' : 'BLOCKED';
}

export function originalRosterRead(request, { origin, session }, spaceId) {
  const endpoint = new URL('/daemon/request/orgfs.members', origin).href;
  if (!session.view || !session.generation || !targetsRoster(request, endpoint, spaceId)) return false;
  const headers = request.headers();
  return headers['x-mobe-view'] === session.view && headers['x-mobe-generation'] === session.generation;
}

export function rosterDenial(lab, body) {
  if (body?.method !== 'orgfs.members' || body.dispatch !== 'dispatched') return null;
  if (body.ok === false && !Object.hasOwn(body, 'result')) {
    return ['MEMBER_REVOKED', 'ORG_ACTION_NOT_AUTHORIZED'].includes(body.code) ? body.code : null;
  }
  if (body.ok !== true || !body.result || Object.hasOwn(body.result, 'refusal')) return null;
  const observed = organizationSignals(lab, [], body.result);
  return observed.reportedRevoked && (observed.emptyRoster || observed.unverifiedRows) ? 'MEMBER_REVOKED' : null;
}

export function groupSignals(lab, entries) {
  const entriesReturned = Array.isArray(entries);
  const exactOriginal = entriesReturned && Boolean(lab.group && lab.original && lab.marker && lab.peers[0].account) &&
    entries.some(row => row?.conversationId === lab.group && row.messageId === lab.original &&
      row.from === 'user:' + lab.peers[0].account && row.message === lab.marker);
  return { entriesReturned, exactOriginal };
}

export function currentMemberSession(target, session, status) {
  return session?.ok === true && session.driver === 'daemon' && session.phase === 'ready' &&
    typeof session.view === 'string' && session.view.length > 0 &&
    typeof session.generation === 'string' && session.generation.length > 0 &&
    session.principal?.owner === target.account && session.principal.actor === 'user:' + target.account &&
    session.principal.node === target.device && status?.ok === true && status.current === true;
}

export async function observeWindows(chat, roster) {
  const reports = [];
  let error;
  for (const inspect of [chat, roster]) {
    try {
      reports.push(await inspect());
    } catch (failure) {
      reports.push({ ready: false });
      error ??= failure;
    }
  }
  return { reports, error };
}

export function focusedRosterRead(requests, request, focus) {
  if (!Number.isFinite(focus) || focus <= 0 || requests.size !== 1 || !requests.has(request)) return false;
  const start = request.timing().startTime;
  return Number.isFinite(start) && start > focus;
}

export function foregroundChanged(before, after) {
  return before.chat === true && before.roster === false && after.chat === false && after.roster === true;
}

export function windowDecision(...windows) {
  const leaks = ['oldRoster', 'oldGroup', 'oldMessage', 'writeEntry'];
  if (windows.some(report => leaks.some(key => report?.[key] === true))) return 'FAIL';
  return windows.length === 2 && windows.every(report => report?.ready === true && report.focused === true &&
    report.current === true && report.removed === true &&
    leaks.every(key => report[key] === false)) ? 'PASS' : 'BLOCKED';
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
