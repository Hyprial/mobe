const refusals = new Set(['not-a-member', 'unknown-space', 'MEMBER_REVOKED', 'ORG_ACTION_NOT_AUTHORIZED']);
export const refused = reply => refusals.has(reply?.code);

export function uncertainListing(reply, space, actor) {
  if (refused(reply)) return false;
  if (reply?.identityError || !Array.isArray(reply?.members)) return true;
  return reply.members.some(row => row.space_id === space && row.user === 'user:' + actor.account && !row.uidRef);
}

export function seat(reply, space, actor) {
  if (!Array.isArray(reply?.members) || reply.identityError) return null;
  const rows = reply.members.filter(row => row.space_id === space && row.user === 'user:' + actor.account);
  if (rows.length !== 1 || !rows[0].uidRef || !Number.isFinite(Date.parse(rows[0].added_at))) return null;
  return rows[0];
}

export function newSeat(previous, authority, replica) {
  return Boolean(previous && authority && replica) &&
    Date.parse(authority.added_at) > Date.parse(previous.added_at) &&
    authority.added_at === replica.added_at && ['space_id', 'user', 'uidRef', 'mode'].every(key =>
      Boolean(previous[key]) && previous[key] === authority[key] && replica[key] === authority[key]);
}

export function sameOperator(before, after) {
  return ['account', 'epoch', 'home', 'state', 'origin'].every(key => Boolean(before[key]) && before[key] === after[key]);
}

export function matchesJoin(result, lab) {
  const expected = ['connect-inviter', 'join-org', 'register-device', 'connect-members'];
  return result?.org === lab.org && result.spaceId === lab.spaceId &&
    Array.isArray(result.steps) && result.steps.length === expected.length &&
    expected.every((kind, i) => result.steps[i]?.kind === kind && result.steps[i].ok === true);
}
