import assert from 'node:assert/strict';
import { test } from 'vitest';
import { onlineReceipt, openReceipt } from './notice-receipt.mjs';

const events = [{ id: 'a', seq: 4, unseen: true }, { id: 'b', seq: 7, unseen: true }];
const before = [['b', true], ['a', true]];
const after = [['b', false], ['a', true]];
const one = [{ eventId: 'b' }];
const good = {
  events, preview: before, offline: before, failed: true, visible: false, original: true,
  first: after, reopened: after, repeated: after, dots: 1, aUnread: 1, bUnread: 0,
  previewWrites: [], offlineWrites: [], firstWrites: one, finalWrites: one,
};

test('the original account opens only B after the offline visit', () => openReceipt(good));
for (const [name, patch] of Object.entries({
  'early preview': { preview: after },
  'early visit': { offline: after },
  'no failed read': { failed: false },
  'target already visible': { visible: true },
  'different document': { original: false },
  'already read': { events: [events[0], { ...events[1], unseen: false }] },
  'wrong order': { events: [events[0], { ...events[1], seq: 1 }] },
  'read all': { firstWrites: [{ throughSeq: 7 }] },
  'read A': { firstWrites: [{ eventId: 'a' }] },
  'ambiguous write': { firstWrites: [{ eventId: 'b', throughSeq: 7 }] },
  'early request': { previewWrites: one },
  'refused request': { offlineWrites: one },
  'late write': { firstWrites: [] },
  'repeated write': { finalWrites: [...one, ...one] },
  'still unread': { first: before },
  'reverted': { reopened: before },
  'visible B badge': { bUnread: 1 },
  'lost A badge': { aUnread: 0 },
  'cleared A later': { repeated: [['b', false], ['a', false]] },
})) test('the same final count cannot excuse ' + name, () => {
  assert.throws(() => openReceipt({ ...good, ...patch }), assert.AssertionError);
});

test('a successful online control cannot satisfy recovery of the original window', () => {
  const { offline, offlineWrites, failed, visible, ...online } = good;
  onlineReceipt(online);
  assert.throws(() => openReceipt(online), assert.AssertionError);
  for (const patch of [{ first: before }, { original: false }, { finalWrites: [] }, { aUnread: 0 }]) {
    assert.throws(() => onlineReceipt({ ...online, ...patch }), assert.AssertionError);
  }
});
