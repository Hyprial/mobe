import assert from 'node:assert/strict';
import { test } from 'vitest';
import { onlineReceipt, openReceipt, visitorIdentity, visitorRefusal } from './notice-receipt.mjs';

const events = [{ id: 'a', seq: 4, unseen: true }, { id: 'b', seq: 7, unseen: true }];
const before = [['b', true], ['a', true]];
const after = [['b', false], ['a', true]];
const one = [{ eventId: 'b' }];
const opening = { clicked: 1, online: 2, changes: [[3, true]], sent: 4, status: 200 };
const good = {
  opening,
  events, preview: before, offline: before, failed: true, visible: false, original: true,
  first: after, reopened: after, repeated: after, dots: 1, aUnread: 1, bUnread: 0,
  previewWrites: [], offlineWrites: [], firstWrites: one, finalWrites: one,
};

test('the original account opens only B after the offline visit', () => openReceipt(good));
test('the original click can finish online before a second click', () => {
  openReceipt({ ...good, opening: { ...opening, changes: [[2.1, false], [3, true], [5, false]] } });
  onlineReceipt({ ...good, opening: { ...opening, online: undefined } });
});

for (const [name, patch] of Object.entries({
  'no click on the target': { clicked: undefined },
  'no online event': { online: undefined },
  'click after recovery': { clicked: 2.5 },
  'bell alone': { changes: [] },
  'before recovery': { changes: [[1.5, true]] },
  'before the member is shown': { sent: 2.1 },
  'same instant with no established order': { sent: 3 },
  'target disappeared': { changes: [[3, true], [3.8, false], [5, true]] },
  'non-main frame or missing timing': { sent: undefined },
  'refused write': { status: 403 },
  'missing reply': { status: undefined },
})) test('rejects a correct final count with ' + name, () => {
  assert.throws(() => openReceipt({ ...good, opening: { ...opening, ...patch } }), assert.AssertionError);
});

test('an online write also waits for the requested member', () => {
  const attempt = { ...opening, online: undefined, changes: [[0.8, true]] };
  assert.throws(() => onlineReceipt({ ...good, opening: attempt }), assert.AssertionError);
  const prior = { ...opening, online: 0.5, changes: [[0.9, true]] };
  assert.throws(() => onlineReceipt({ ...good, opening: prior }), assert.AssertionError);
});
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

const guest = { space_id: 'east', user: 'user:visitor-1@example.invalid' };
const verify = rows => visitorIdentity(rows, 'east', 'visitor-1@example.invalid');
test('the unauthenticated fixture never switches to a successful visit when given an identity', () => {
  verify([guest]);
  for (const variant of [{ uidRef: 'u.other' }, { uidRef: '' }, { space_id: 'west' }]) {
    assert.throws(() => verify([{ ...guest, ...variant }]), assert.AssertionError);
  }
  assert.throws(() => verify([]), assert.AssertionError);
  assert.throws(() => verify([guest, guest]), assert.AssertionError);
});

for (const text of [
  '成员名册无法核验。组织网络尚未就绪。请稍后重试。',
  '请确认双方选中了同一组织，再重新读取名册。若入组时只登记了设备，请联系组织所有者核对账号。',
  '成员名册尚未通过当前账号、组织和空间核验，请重新读取。',
  '已更新名册，仍有成员身份未核验。',
  '成员名册未能确认，请重新读取。',
  '成员读取失败',
  '组织读取失败',
]) test('accepts an explicit refusal: ' + text, () => assert.match(text, visitorRefusal));

for (const text of [
  '重新读取成员身份', '重新读取名册', '正在核对组织名册，请稍候。', '成员身份已核验', '重新读取', '创建失败', '重试', '无法私聊', '其他消息读取失败',
]) test('unrelated or pending feedback cannot confirm refusal: ' + text, () => assert.doesNotMatch(text, visitorRefusal));
