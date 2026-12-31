import assert from 'node:assert/strict';
import test from 'node:test';
import { matchesJoin, newSeat, sameOperator, seat, uncertainListing } from './evidence.mjs';

const space = 'original';
const target = { account: 'reader', device: 'desktop' };
const original = { space_id: space, user: 'user:reader', mode: 'rw',
  added_at: '2026-11-01T12:00:00Z', uidRef: 'u.reader' };
const current = { ...original, added_at: '2026-11-01T12:01:00Z' };

test('the new seat needs a unique current row on the original account and directory', () => {
  const read = result => seat(result, space, target);
  assert.deepEqual(read({ members: [current] }), current);
  for (const reply of [{ members: [current], identityError: 'ROSTER_ROLLBACK' }, { members: [] },
    { members: [original, current] }, { members: [{ ...current, space_id: 'different' }] },
    { members: [{ ...current, user: 'user:other' }] }, { members: [{ ...current, uidRef: '' }] }]) {
    assert.equal(read(reply), null);
  }
});

test('an old row, a different identity or an out-of-date replica cannot prove readmission', () => {
  assert.ok(newSeat(original, current, current));
  for (const changed of [original, { ...current, added_at: 'invalid' }, { ...current, mode: 'owner' },
    { ...current, added_at: '2026-10-31T11:00:00Z' }, { ...current, user: 'user:other' },
    { ...current, space_id: 'other' }, { ...current, uidRef: 'u.somebody' }]) {
    assert.equal(newSeat(original, changed, changed), false);
    assert.equal(newSeat(original, current, changed), false);
  }
});

test('unavailable identity evidence is distinct from a readable roster without a fresh seat', () => {
  const uncertain = reply => uncertainListing(reply, space, target);
  for (const reply of [{ identityError: 'ROSTER_CHANGED' }, { members: [{ ...current, uidRef: '' }] },
    { members: [current], identityError: 'ROSTER_ROLLBACK' }, { code: 'UNVERIFIED' }]) {
    assert.ok(uncertain(reply));
  }
  for (const reply of [{ members: [original] }, { members: [] }, { code: 'not-a-member' },
    { members: [current] }, { members: [current, original] }]) {
    assert.equal(uncertain(reply), false);
  }
});

test('a new profile, restarted daemon or a fresh client directory invalidates the experiment', () => {
  const before = { account: target.account, epoch: 'session', home: 'a', state: 'b', origin: 'https://lab.invalid' };
  assert.ok(sameOperator(before, { ...before }));
  for (const key of Object.keys(before)) assert.equal(sameOperator(before, { ...before, [key]: 'different' }), false);
});

test('a completed join needs all four successful steps and the original organization', () => {
  const steps = ['connect-inviter', 'join-org', 'register-device', 'connect-members'].map(kind => ({ kind, ok: true }));
  const result = { org: 'group-original', spaceId: space, steps };
  const verify = data => matchesJoin(data, result);
  assert.ok(verify(result));
  for (const update of [{ org: 'group-b' }, { spaceId: 'b' }, { steps: steps.slice(1) },
    { steps: { ...steps, length: 4 } }, { steps: [null, ...steps.slice(1)] },
    { steps: [...steps].reverse() }, { steps: [...steps.slice(0, 3), { ...steps[3], ok: false }] }]) {
    assert.equal(verify({ ...result, ...update }), false);
  }
});
