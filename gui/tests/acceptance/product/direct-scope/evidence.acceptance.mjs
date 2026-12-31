import assert from 'node:assert/strict';
import test from 'node:test';
import { copiesOld, draftState, mappedPair, membership, separate } from './evidence.mjs';

const self = { account: 'reader', uid: 'u.reader', device: 'first' };
const peer = { account: 'colleague', uid: 'u.peer', device: 'second' };
const source = { org: 'group-a', spaceId: 'a', name: '同名组织' };
const member = person => ({ space_id: 'a', user: 'user:' + person.account, uidRef: person.uid });
const rows = [member(self), member(peer)];
const legacy = { doc: 'c.old', send: 'old', marker: '旧消息', id: 'm1' };

test('canonical member identities must match the space on both sides', () => {
  assert.ok(membership({ members: rows }, source, self, peer));
  for (const changed of [{ uidRef: self.uid }, { uidRef: 'u.other' }, { space_id: 'b' }, { user: 'user:other' }]) {
    assert.ok(!membership({ members: [rows[0], { ...rows[1], ...changed }] }, source, self, peer));
  }
  assert.ok(!membership({ members: rows, identityError: 'MEMBER_UNKNOWN' }, source, self, peer));
  assert.ok(!membership({ members: [...rows, rows[1]] }, source, self, peer));
});

test('a selected peer must match the actual direct document, not a similar address or caption', () => {
  const id = 'user:' + peer.uid;
  const row = { peer: id, doc: legacy.doc, selected: true };
  const pair = mappedPair([row], id, legacy, false);
  assert.deepEqual(pair, { doc: legacy.doc, send: legacy.send });
  assert.throws(() => mappedPair([{ ...row, peer: id + '-other' }], id, legacy, false), assert.AssertionError);
  assert.equal(mappedPair([{ ...row, selected: false }], id, legacy, false), null);
  assert.deepEqual(mappedPair([], id, legacy, true), pair);
  assert.deepEqual(mappedPair([{ ...row, doc: legacy.send }], id, legacy, false), pair);
  assert.throws(() => mappedPair([row, row], id, legacy, false), assert.AssertionError);
});

test('changing a title or hiding only the old row cannot prove distinct conversations', () => {
  const fresh = { doc: 'c.new', send: 'new' };
  assert.ok(separate(legacy, fresh));
  assert.ok(!separate(legacy, legacy));
  assert.ok(!separate(legacy, { ...fresh, send: legacy.send }));
  assert.ok(!separate(legacy, { ...fresh, doc: legacy.doc }));
  assert.equal(separate(legacy, null), null);
  assert.equal(separate(legacy, { doc: fresh.doc }), null);
  for (const leak of [{ visible: true }, { rows: [{ doc: legacy.doc }] }, { preview: legacy.marker }]) {
    assert.ok(copiesOld({ rows: [], preview: '', visible: false, ...leak }, legacy));
  }
  assert.ok(!copiesOld({ rows: [{ doc: 'unrelated' }], preview: '', visible: false }, legacy));
});

test('draft leakage, replacement and missing restoration are independent failures', () => {
  assert.ok(draftState('', ''));
  assert.ok(draftState('first', 'first'));
  assert.ok(!draftState('first', ''));
  assert.ok(!draftState('', 'first'));
  assert.ok(!draftState('second', 'first'));
  assert.ok(!draftState('first and second', 'first'));
});
