export const confirmedMembership = /^已核实所选组织的当前成员资格，原邀请结果仍未知。$/;

export function accepts(body, target) {
  const expected = ['connect-inviter', 'join-org', 'register-device', 'connect-members'];
  const steps = body?.result?.steps;
  return body?.ok === true && body.result?.org === target.org && body.result.spaceId === target.spaceId &&
    Array.isArray(steps) && steps.length === expected.length &&
    expected.every((kind, index) => steps[index]?.kind === kind && steps[index].ok === true);
}

export function receiptAction(event, response, target) {
  const { request, responseErrorReason, responseStatusCode } = event;
  if (responseErrorReason || !target.link || request.method !== 'POST' ||
    JSON.parse(request.postData ?? '{}')?.link !== target.link) return 'reject';
  const raw = response.base64Encoded ? Buffer.from(response.body, 'base64').toString('utf8') : response.body;
  const body = JSON.parse(raw);
  if (body?.ok === false && body.code === 'REQUEST_PENDING') return 'pending';
  return responseStatusCode >= 200 && responseStatusCode < 300 && accepts(body, target) ? 'drop' : 'reject';
}

export function readOnly(methods) {
  const changes = new Set(['org.join', 'org.request', 'service.grant', 'service.revoke', 'network.expose',
    'conversations.create', 'message.send', 'conversations.members.add', 'conversations.post']);
  return !methods.some(method => changes.has(method));
}

export function permittedAttempt(state, params, link) {
  return !!link && params?.link === link && !state.busy && !state.lost && (!state.attempts || state.pending);
}

function seats(snapshot, target) {
  if (!snapshot || snapshot.identityError || snapshot.members?.length !== 2) return null;
  const rows = [target.owner, target.member].map(account => snapshot.members.find(row =>
    row.space_id === target.spaceId && row.user === 'user:' + account));
  const keys = rows.map(row => row?.uidRef);
  if (keys.some(key => typeof key !== 'string' || !/^u\..+/.test(key)) || keys[0] === keys[1]) return null;
  return keys;
}

export function matchesRoster(snapshot, target) {
  const keys = seats(snapshot, target);
  return !!keys && keys[0] === target.ownerUid && keys[1] === target.memberUid;
}

export function verified({ login, list, self, authority, local }, target) {
  if (!login?.authenticated || login.loginExpired || !login.deviceReady || login.owner !== target.member ||
    self?.owner !== target.member || !target.device || self.deviceId !== target.device) return false;
  const matches = list.filter(row => row.org === target.org || row.spaceId === target.spaceId);
  if (matches.length !== 1) return false;
  const [entry] = matches;
  if (entry.org !== target.org || entry.spaceId !== target.spaceId ||
    entry.role !== 'member' || entry.state !== 'active') return false;
  return list.some(row => row.org === target.existing && row.state === 'active') &&
    matchesRoster(authority, target) && matchesRoster(local, target);
}
