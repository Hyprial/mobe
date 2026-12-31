import { isOriginalSeat } from '../removal/evidence.mjs';

export function controlSeat(items, group, peer) {
  if (isOriginalSeat(items, group, peer)) return 'PASS';
  const row = items?.[0];
  if (items?.length === 1 && group.join && row?.joinId === group.join &&
      row.account === 'user:' + peer.account && row.organization === group.org &&
      row.conversationId === group.id && row.available === false && ['left', 'removed'].includes(row.phase)) {
    return 'FAIL';
  }
  return 'BLOCKED';
}
