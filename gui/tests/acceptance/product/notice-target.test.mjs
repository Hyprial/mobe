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

async function opened(peer, requests, exposure = null, hidden = false) {
  vi.useFakeTimers();
  const page = new EventEmitter();
  const frame = {};
  let marker, clicked = false;
  const button = document.createElement('button');
  const surface = document.createElement('div');
  surface.innerHTML = '<section data-page="org"><div data-org-section="members"><li><span>removed</span></li></div></section>';
  document.body.append(surface);
  const start = Date.now();
  for (const node of surface.querySelectorAll('*')) {
    Object.defineProperty(node, 'innerText', { get: () => node.textContent });
    node.checkVisibility = options => {
      assert.equal(options.opacityProperty, true);
      assert.equal(options.visibilityProperty, true);
      const now = Date.now() - start;
      return !(hidden && node.matches('span')) && (!clicked || (exposure && now >= exposure[0] && now < exposure[1]));
    };
  }
  const proof = peer ? { member: true } : { refused: true };
  const control = {
    evaluate: async (_, id) => { marker = id; },
    evaluateHandle: async (fn, arg) => {
      const value = fn(button, arg);
      return { evaluate: async read => read(value), dispose() {} };
    },
    click: async () => {
      page.emit('console', { type: () => 'debug', text: () => marker });
      clicked = true;
      button.click();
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
    const verdict = newNoticeResult(page, control, {
      ...original, peer, excluded: ['removed'], roster: peer ? ['remaining'] : null,
    }).then(value => ({ value }), error => ({ error }));
    await vi.advanceTimersByTimeAsync(7000);
    const { value, error } = await verdict;
    assert.equal(page.listenerCount('request'), 0);
    assert.equal(page.listenerCount('console'), 0);
    if (error) throw error;
    return value;
  } finally {
    surface.remove();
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

for (const [label, responses, window] of [
  ['old then clean', [{ result: { members: [remaining, removed] }, finish: 4 }, { result: current, at: 552 }], [80, 550]],
  ['old then wrong space', [{ result: current }, { result: { members: [{ ...remaining, space_id: 'x' }] }, at: 600 }], [110, 300]],
  ['clean then old then clean', [{ result: current }, { result: { members: [remaining, removed] }, at: 525 }, { result: current, at: 1250 }], [650, 980]],
  ['brief stale rendering after confirmation', [{ result: current }], [725, 786]],
  ['late stale rendering while waiting for outstanding reads', [{ result: current }, { result: current, finish: 10000 }], [4880, 5100]],
  ['stale rendering without a reply', [], [90, 250]],
]) {
  test('a visible removed member fails even after a refresh: ' + label, async () => {
    await assert.rejects(opened('remaining', responses, window), { name: 'AssertionError', message: /removed member/i });
  });
}

test('an inconsistent reply alone cannot prove either stale rendering or a clean result', async () => {
  const stale = { members: [remaining, removed] };
  const changed = { members: [remaining, { ...removed, user: 'user:different' }] };
  for (const result of [stale, changed]) {
    assert.equal(await opened('remaining', [{ result }, { result: current, at: 550 }]), false);
  }
  assert.equal(await opened('remaining', [{ result: current }], [60, 550], true), true);
});

test('a briefly visible fallback member fails after a deleted organization notice', async () => {
  await assert.rejects(opened(null, [{ result: absent }], [650, 890]), { name: 'AssertionError', message: /removed member/i });
});
