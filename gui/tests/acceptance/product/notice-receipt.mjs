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
  onlineReceipt(receipt);
}

export function onlineReceipt(receipt) {
  previewReceipt(receipt);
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
