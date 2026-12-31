import assert from 'node:assert/strict';

export function previewReceipt({ events: [a, b], preview, previewWrites }) {
  assert.ok(a.id && b.id && a.id !== b.id && a.seq < b.seq && a.unseen === true && b.unseen === true);
  assert.deepEqual(preview, [[b.id, true], [a.id, true]]);
  assert.deepEqual(previewWrites, []);
}

export function offlineReceipt({ events: [a, b], failed, visible, offline, offlineWrites }) {
  assert.equal(failed, true);
  assert.equal(visible, false);
  assert.deepEqual(offline, [[b.id, true], [a.id, true]]);
  assert.deepEqual(offlineWrites, []);
}

export function openReceipt(receipt) {
  offlineReceipt(receipt);
  const { clicked, online } = receipt.opening;
  assert.ok(Number.isFinite(online) && online > clicked);
  onlineReceipt(receipt);
}

export function onlineReceipt(receipt) {
  previewReceipt(receipt);
  const { clicked, online, changes, sent, status } = receipt.opening;
  assert.ok(Number.isFinite(clicked) && Number.isFinite(sent) && clicked > 0 && sent > clicked);
  const last = changes.filter(([at]) => at <= sent).at(-1);
  assert.ok(last && last[1] === true && last[0] > Math.max(clicked, online ?? clicked) && last[0] < sent,
    'Expected the target member to be presented before confirming the notification');
  assert.equal(status, 200);
  const { events: [a, b], first, reopened, repeated, dots, aUnread, bUnread, original, firstWrites, finalWrites } = receipt;
  assert.equal(original, true);
  assert.deepEqual(firstWrites, [{ eventId: b.id }]);
  assert.deepEqual(finalWrites, firstWrites);
  assert.equal(bUnread, 0);
  const after = [[b.id, false], [a.id, true]];
  assert.deepEqual(first, after);
  assert.deepEqual(reopened, after);
  assert.deepEqual(repeated, after);
  assert.deepEqual([dots, aUnread], [1, 1]);
}

export function visitorIdentity(members, space, peer) {
  const matches = members.filter(member => member.user === 'user:' + peer);
  assert.equal(matches.length, 1);
  assert.equal(matches[0].space_id, space);
  assert.ok(!Object.hasOwn(matches[0], 'uidRef'));
}

export const visitorRefusal = /(?:成员|组织)读取失败|(?:成员身份|名册).{0,15}(?:无法核验|未核验|未能确认|未通过|尚未通过)|请确认双方选中了同一组织，?再重新读取名册/u;
