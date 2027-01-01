import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { test, vi } from 'vitest';
import { trackConfirmations, finalAttempts, watchMember, recoverVisit, onlineReceipt, openReceipt, visitorIdentity, visitorRefusal } from './notice-receipt.mjs';

const events = [{ id: 'a', seq: 4, unseen: true }, { id: 'b', seq: 7, unseen: true }];
const before = [['b', true], ['a', true]];
const after = [['b', false], ['a', true]];
const one = [{ eventId: 'b' }];
const networkRequest = { id: 'write', main: true, sent: 4, responses: [200] };
const network = change => [{ ...networkRequest, ...change }];
const opening = { clicked: 1, online: 2, changes: [[3, true]], dispatch: [[3.5, true]], network: network() };
const reply = { schemaVersion: 1, method: 'notifications.seen', ok: true, dispatch: 'dispatched', result: { unseenCount: 1 } };
const good = {
  opening, reply,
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
  'before the member is shown': { network: network({ sent: 2.1 }) },
  'same instant with no established order': { network: network({ sent: 3 }) },
  'target disappeared': { changes: [[3, true], [3.3, false], [5, true]] },
  'non-main frame or missing timing': { network: network({ sent: undefined }) },
  'refused write': { network: network({ responses: [403] }) },
  'missing reply': { network: network({ responses: [] }) },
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

const waiting = { items: before, count: 2, writes: [] };
const sent = { ...waiting, writes: one, sent: 4 };
const done = { items: after, count: 1, writes: one, sent: 4, status: 200 };

async function reconnect(readings, duringRetry) {
  const steps = [];
  const clock = { clicked: 1, online: 2, changes: [[3, true]], dispatch: [[3.9, true]] };
  const states = readings.slice();
  let value;
  const sample = async () => {
    value = states.shift() ?? value;
    clock.network = value.sent === undefined ? [] :
      network({ sent: value.sent, responses: value.status === undefined ? [] : [value.status] });
    return value;
  };
  const receipt = { events, opening: clock };
  const resumed = await recoverVisit(receipt, {
    sample,
    writes: () => value.writes,
    reveal: async () => { steps.push('open'); },
    retry: async () => {
      steps.push('retry');
      clock.retried = duringRetry ? 4.1 : 3.5;
    },
    wait: async fn => {
      for (let i = 0; i < 5; i++) if (await fn()) return;
      assert.fail('Never confirmed');
    },
  });
  openReceipt({ ...good, opening: clock, first: value.items, firstWrites: value.writes });
  return { resumed, steps };
}

for (const [why, readings, steps, automatic] of [
  ['already opened', [done], [], true],
  ['first sample in flight', [sent, done], [], true],
  ['completion between list and count', [{ ...sent, count: 1 }, done], [], true],
  ['response before status', [{ ...done, status: undefined }, done], [], true],
  ['header before snapshot', [{ ...sent, status: 200 }, done], [], true],
  ['late automatic reply', [waiting, done], ['open'], true],
  ['in flight just before retry', [waiting, sent, sent, done], ['open'], true],
  ['manual retry', [waiting, waiting, sent, done], ['open', 'retry'], false],
  ['automatic during click', [waiting, waiting, done], ['open', 'retry'], true],
]) test('same window read timing: ' + why, async () => {
  assert.deepEqual(await reconnect(readings, why === 'automatic during click'), { steps, resumed: automatic });
});

for (const [why, readings] of [
  ['target missing', [waiting, { ...done, items: [['a', true]] }, done]],
  ['read all', [waiting, { ...done, items: [['b', false], ['a', false]], count: 0 }, done]],
  ['wrong target', [{ ...sent, writes: [{ eventId: 'a' }] }, done]],
  ['duplicate', [waiting, sent, { ...done, writes: [...one, ...one] }]],
  ['no reply', [sent]],
  ['refusal', [{ ...sent, status: 403 }, done]],
  ['lost write', [{ ...done, writes: [] }]],
  ['never applied', [{ ...sent, status: 200 }]],
  ['stale count', [{ ...done, count: 2 }]],
  ['missing second click', [waiting, waiting, { ...done, sent: undefined }]],
]) test('invalid same window transition: ' + why, async () => {
  await assert.rejects(reconnect(readings), assert.AssertionError);
});

for (const change of ['scroll', 'resize', 'transition']) {
  test('member visibility changes with no DOM mutation on ' + change, () => {
    const view = document.createElement('div');
    view.innerHTML = '<div data-notification-id="b"><button>open</button></div>' +
      '<section data-org-section="members"><span>乙</span></section>';
    document.body.append(view);
    const member = view.querySelector('span');
    let onScreen = true;
    let frame;
    const changes = [];
    vi.stubGlobal('requestAnimationFrame', fn => { frame = fn; return 42; });
    vi.stubGlobal('cancelAnimationFrame', id => { assert.equal(id, 42); frame = undefined; });
    vi.stubGlobal('console', Object.assign(Object.create(console), { timeStamp: label => changes.push(label) }));
    const hit = Object.getOwnPropertyDescriptor(document, 'elementFromPoint');
    Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: () => onScreen ? member : null });
    const refresh = () => {
      if (change === 'transition') frame?.();
      else if (change === 'resize') window.dispatchEvent(new Event('resize'));
      else view.dispatchEvent(new Event('scroll'));
    };
    member.checkVisibility = () => true;
    member.getBoundingClientRect = () => ({ width: 12, height: 12, left: 5, top: onScreen ? 5 : -80 });
    let tracker;
    try {
      tracker = watchMember(view.querySelector('button'), { target: '乙', prefix: 'test-' });
      assert.deepEqual(changes, ['test-shown']);
      onScreen = false;
      refresh();
      refresh();
      assert.deepEqual(changes, ['test-shown', 'test-hidden']);
      onScreen = true;
      refresh();
      assert.deepEqual(changes, ['test-shown', 'test-hidden', 'test-shown']);
      const timing = { ...opening, dispatch: [[5.2, true]], changes: changes.map((name, i) => [3 + i, name === 'test-shown']) };
      assert.throws(() => openReceipt({ ...good, opening: { ...timing, dispatch: [[4.3, true]], network: network({ sent: 4.5 }) } }), assert.AssertionError);
      openReceipt({ ...good, opening: { ...timing, network: network({ sent: 5.5 }) } });
      tracker.stop();
      tracker = undefined;
      assert.equal(frame, undefined);
      onScreen = false;
      window.dispatchEvent(new Event('scroll'));
      assert.equal(changes.length, 3);
    } finally {
      tracker?.stop();
      if (hit) Object.defineProperty(document, 'elementFromPoint', hit);
      else delete document.elementFromPoint;
      vi.unstubAllGlobals();
      view.remove();
    }
  });
}

test('the single seen response confirms exactly one remaining item', () => {
  for (const patch of [null, { ok: false }, { dispatch: 'not-dispatched' }, { method: 'notifications.status' },
    { schemaVersion: 2 }, { result: null }, { result: { unseenCount: 2 } }, { result: { unseenCount: 0 } }]) {
    const changed = { ...good, reply: patch && { ...reply, ...patch } };
    assert.throws(() => openReceipt(changed), assert.AssertionError);
  }
});

test('the dispatch samples the target before a pending scroll event or animation frame', () => {
  const view = document.createElement('div');
  view.innerHTML = '<div data-notification-id="b"><button>open</button></div>' +
    '<section data-org-section="members"><span>乙</span></section>';
  document.body.append(view);
  const member = view.querySelector('span');
  let onScreen = true;
  const calls = [];
  const endpoint = new URL('/daemon/request/notifications.seen', location.href).href;
  const original = vi.fn(() => { calls.push('network'); });
  const init = { method: 'POST', body: JSON.stringify({ eventId: 'b' }) };
  vi.stubGlobal('fetch', original);
  vi.stubGlobal('console', Object.assign(Object.create(console), { timeStamp: label => calls.push(label) }));
  const hit = Object.getOwnPropertyDescriptor(document, 'elementFromPoint');
  Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: () => onScreen ? member : null });
  member.checkVisibility = () => true;
  member.getBoundingClientRect = () => ({ width: 12, height: 12, left: 5, top: onScreen ? 5 : -80 });
  let tracker;
  try {
    tracker = watchMember(view.querySelector('button'), { target: '乙', prefix: 'test-', endpoint });
    onScreen = false;
    window.fetch(endpoint, init);
    assert.deepEqual(calls, ['test-shown', 'test-hidden', 'test-dispatch-hidden', 'network']);
    onScreen = true;
    window.fetch(endpoint, init);
    assert.deepEqual(calls.slice(4), ['test-shown', 'test-dispatch-shown', 'network']);
    assert.deepEqual(original.mock.calls, [[endpoint, init], [endpoint, init]]);
    tracker.stop();
    tracker = undefined;
    assert.equal(window.fetch, original);
  } finally {
    tracker?.stop();
    if (hit) Object.defineProperty(document, 'elementFromPoint', hit);
    else delete document.elementFromPoint;
    vi.unstubAllGlobals();
    view.remove();
  }
});

test('a stale visible sample cannot validate a hidden or unobserved dispatch', () => {
  for (const dispatch of [[], [[3.5, false]], [[2.9, true]], [[4.1, true]], [[3.6, true], [3.9, true]], undefined]) {
    assert.throws(() => onlineReceipt({ ...good, opening: { ...opening, dispatch } }), assert.AssertionError);
  }
});

test('count every seen attempt until the last badge observation has completed', async () => {
  for (const expected of [[], one]) {
    for (const late of ['same', 'extra-frame', 'total-only', 'none']) {
      let writes = expected.slice();
      let total = writes.length;
      const finish = () => finalAttempts(expected, {
        writes: () => writes.slice(), count: () => total, stable: async () => {}, badge: async () => {
          await Promise.resolve();
          if (late !== 'none') total += 1;
          if (late === 'same') writes.push(one[0]);
          if (late === 'extra-frame') writes.push(null);
        },
      });
      if (late === 'none') assert.deepEqual(await finish(), expected);
      else await assert.rejects(finish, assert.AssertionError);
    }
  }
});

test('dispatch uses the synchronous view even if it changes before the network event', () => {
  for (const transition of [[[3.6, false]], [[3.6, false], [3.7, true]]]) {
    openReceipt({ ...good, opening: { ...opening, changes: [...opening.changes, ...transition] } });
  }
  for (const time of [NaN, Infinity, -Infinity, null, '3.5']) {
    assert.throws(() => openReceipt({ ...good, opening: { ...opening, dispatch: [[time, true]] } }), assert.AssertionError);
  }
});

test('a matching badge cannot mask a second attempt while confirming the final snapshot', async () => {
  for (const late of ['same', 'frame', 'total', 'trace', 'none']) {
    const writes = one.slice();
    let total = 1;
    const order = [];
    const finish = () => finalAttempts(one, {
      badge: async () => { order.push('badge'); },
      stable: async () => {
        await Promise.resolve();
        order.push('snapshot');
        if (late !== 'none' && late !== 'trace') total += 1;
        if (late === 'same' || late === 'trace') writes.push(one[0]);
        if (late === 'frame') writes.push(null);
      },
      writes: () => writes.slice(), count: () => total,
    });
    if (late === 'none') assert.deepEqual(await finish(), one);
    else await assert.rejects(finish, assert.AssertionError);
    assert.deepEqual(order, ['badge', 'snapshot']);
  }
});


for (const [reason, network] of [
  ['a repeated request after 200', [networkRequest, { ...networkRequest, id: 'late', responses: [] }]],
  ['a second 200', [networkRequest, { ...networkRequest, id: 'other' }]],
  ['a repeated request ID', [networkRequest, networkRequest]],
  ['two responses for one attempt', [{ ...networkRequest, responses: [403, 200] }]],
  ['a refused request', [{ ...networkRequest, responses: [403] }]],
  ['a subframe request', [{ ...networkRequest, main: false }]],
  ['a missing request ID', [{ ...networkRequest, id: undefined }]],
  ['a missing timestamp', [{ ...networkRequest, sent: undefined }]],
  ['a lost response', [{ ...networkRequest, responses: [] }]],
  ['a request that failed after headers', [{ ...networkRequest, failed: true }]],
  ['an empty network trace', []],
]) test('a single browser write and a correct badge cannot mask ' + reason, async () => {
  const trace = { ...opening, network };
  const receipt = { ...good, opening: trace };
  assert.throws(() => onlineReceipt(receipt), assert.AssertionError);
  await assert.rejects(recoverVisit(receipt, {
    sample: async () => done, writes: () => one,
    reveal: vi.fn(), retry: vi.fn(), wait: async ready => assert.ok(await ready()),
  }), assert.AssertionError);
});

test('network observations keep each attempt and only its own response', () => {
  const endpoint = 'seen';
  const session = new EventEmitter();
  const network = trackConfirmations(session, 'top', endpoint);
  const request = (requestId, frameId, url, timestamp) => session.emit('Network.requestWillBeSent',
    { requestId, frameId, request: { method: 'POST', url }, timestamp });
  const respond = (requestId, status) => session.emit('Network.responseReceived', { requestId, response: { status } });
  request('other', 'top', 'list', 3.8);
  request('write', 'top', 'seen', 4);
  respond('other', 200);
  assert.throws(() => openReceipt({ ...good, opening: { ...opening, network } }), assert.AssertionError);
  respond('write', 200);
  openReceipt({ ...good, opening: { ...opening, network } });
  request('late', 'top', 'seen', 4.2);
  assert.equal(network.length, 2);
  assert.deepEqual(network[1].responses, []);
  assert.throws(() => openReceipt({ ...good, opening: { ...opening, network } }), assert.AssertionError);
  respond('late', 403);
  assert.deepEqual(network.map(item => item.responses), [[200], [403]]);
  session.emit('Network.loadingFailed', { requestId: 'late' });
  assert.ok(network[1].failed && !network[0].failed);
  request('foreign', 'elsewhere', 'seen', 5);
  assert.equal(network[2].main, false);
});
