import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { test, vi } from 'vitest';
import { memberRoster } from './reader-evidence.mjs';
import { newNoticeResult } from './notice-target.mjs';

const original = { org: 'org-b', space: 'b' };
const other = { org: 'org-a', spaceId: 'a' };
const remaining = { space_id: 'b', user: 'user:remaining' };
const removed = { space_id: 'b', user: 'user:removed' };
const absent = { orgs: [other] };
const current = { members: [remaining] };
const present = { orgs: [other, { org: original.org, spaceId: original.space }] };

async function opened(peer, requests) {
  vi.useFakeTimers();
  const page = new EventEmitter();
  const frame = {};
  let marker, clicked = false;
  const proof = peer ? { member: true } : { refused: true };
  const control = {
    evaluate: async (_, id) => { marker = id; },
    click: async () => {
      page.emit('console', { type: () => 'debug', text: () => marker });
      clicked = true;
      for (const { result, at = 0, finish = 0, spaceId = 'b', foreign, subframe, failed } of requests) {
        const method = peer ? 'orgfs.members' : 'org.list';
        setTimeout(() => page.emit('request', {
          method: () => 'POST',
          url: () => (foreign ? 'http://other.invalid/' : page.url()) + method,
          frame: () => subframe ? {} : frame,
          postDataJSON: () => peer ? { spaceId } : {},
          response: () => new Promise(resolve => setTimeout(() => resolve({
            ok: () => !failed, json: async () => ({ ok: true, result }),
          }), finish)),
        }), at);
      }
    },
  };
  Object.assign(page, {
    url: () => 'http://localhost/',
    mainFrame: () => frame,
    locator: () => ({ isVisible: async () => false }),
    evaluateHandle: async () => ({ rows: clicked ? [{ node: {}, text: 'updated', ...proof }] : [], dispose() {} }),
    evaluate: async (fn, [before, after, kind]) => fn([before.rows, after.rows, kind]),
  });
  try {
    const verdict = newNoticeResult(page, control, { ...original, peer });
    await vi.advanceTimersByTimeAsync(7000);
    const result = await verdict;
    assert.equal(page.listenerCount('request'), 0);
    assert.equal(page.listenerCount('console'), 0);
    return result;
  } finally {
    vi.useRealTimers();
  }
}

for (const [label, peer, valid, invalid] of [
  ['deleted organization', null, absent, present],
  ['original organization', null, absent, { orgs: [{ ...other, org: original.org }] }],
  ['original space', null, absent, { orgs: [{ ...other, spaceId: original.space }] }],
  ['wrong space', 'remaining', current, { members: [{ ...remaining, space_id: 'a' }] }],
  ['mixed spaces', 'remaining', current, { members: [remaining, { ...removed, space_id: 'a' }] }],
  ['missing space', 'remaining', current, { members: [{ user: remaining.user }] }],
]) {
  test('a later contradiction invalidates the result for ' + label, async () => {
    assert.equal(await opened(peer, [{ result: valid, finish: 13 }, { result: invalid, finish: 66 }]), false);
    assert.equal(await opened(peer, [{ result: valid, finish: 13 }, { result: invalid, finish: 800 }]), false);
  });
  test('reversed completion cannot hide contradictory evidence for ' + label, async () => {
    assert.equal(await opened(peer, [{ result: invalid, finish: 550 }, { result: valid, finish: 15 }]), false);
  });
}

for (const [name, peer, result] of [['member', 'remaining', current], ['refusal', null, absent]]) {
  test(name + ' requires all matching reads to settle and agree', async () => {
    assert.equal(await opened(peer, [{ result }, { result, finish: 900 }]), true);
    assert.equal(await opened(peer, [{ result }, { result, finish: 10000 }]), false);
    assert.equal(await opened(peer, [{ result }, { result, failed: true }]), false);
    assert.equal(await opened(peer, [{ result }, { result: {}, at: 480 }]), false);
  });
  test(name + ' ignores other origins and frames', async () => {
    assert.equal(await opened(peer, [{ result }, { result: {}, foreign: true }, { result: {}, subframe: true }]), true);
  });
}

test('a different requested space cannot prove or invalidate the member lookup', async () => {
  assert.equal(await opened('remaining', [{ result: current, spaceId: 'elsewhere' }]), false);
  assert.equal(await opened('remaining', [{ result: current }, { result: {}, spaceId: 'elsewhere' }]), true);
});

test('a request during the final observation interval still disqualifies the earlier result', async () => {
  assert.equal(await opened(null, [{ result: absent }, { result: present, at: 4800 }]), false);
});

test('independent member evidence requires usable, distinct identities', () => {
  for (const result of [
    {}, { identityError: true, members: [remaining] }, { members: [null] },
    { members: [{ space_id: 'b', user: 'user:' }] }, { members: [{ space_id: 'b', user: 1 }] },
    { members: [remaining, { ...remaining, user: 'remaining' }] },
  ]) assert.equal(memberRoster(result, 'b'), null);
});

for (const members of [[remaining, removed], [remaining]]) {
  test('all ' + members.length + ' independent roster rows must belong to the original space', () => {
    assert.deepEqual(memberRoster({ members }, 'b'), members.map(m => m.user.slice(5)).sort());
    for (const space_id of ['a', undefined]) {
      for (let i = 0; i < members.length; ++i) {
        const mixed = members.map((row, index) => index === i ? { ...row, space_id } : row);
        assert.equal(memberRoster({ members: mixed }, 'b'), null);
      }
    }
  });
}
