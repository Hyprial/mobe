import assert from 'node:assert/strict';
import test from 'node:test';
import { admitted, confirmOriginal, matchesWrite, noRepeatedRead, rosterMatches, switchRejected, targetRead } from './evidence.mjs';

const source = { org: 'group-a', spaceId: 'a', from: 'user:member', conversationId: 'project', joinId: 'first' };
const seat = { organization: source.org, account: source.from, conversationId: source.conversationId,
  joinId: source.joinId, phase: 'member', available: true };
const target = { org: 'group-b', spaceId: 'b' };

test('a selected organization or group name cannot substitute for a current seat', () => {
  assert.ok(admitted([seat], source));
  for (const change of [{ organization: null }, { organization: target.org }, { account: 'user:other' },
    { conversationId: 'elsewhere' }, { phase: 'removed' }, { available: false }, { joinId: 'replacement' }]) {
    assert.equal(admitted([{ ...seat, ...change }], source), false);
  }
  for (const rows of [[], [seat, seat]]) assert.equal(admitted(rows, source), false);
  assert.equal(admitted([{ ...seat, joinId: '' }], { ...source, joinId: '' }), false);
});

test('a roster must match the target space and the signed-in account', () => {
  const row = { user: source.from, space_id: target.spaceId };
  assert.ok(rosterMatches({ members: [row] }, target, [source.from]));
  for (const members of [[], [row, row], [{ ...row, user: 'user:other' }], [{ ...row, space_id: source.spaceId }]]) {
    assert.equal(rosterMatches({ members }, target, [source.from]), false);
  }
  assert.equal(rosterMatches({ members: [row], identityError: 'unverified' }, target, [source.from]), false);
});

test('the failed switch intercepts only a request for the second organization', () => {
  const origin = 'https://isolated.invalid';
  const request = (method, data, base = origin, verb = 'POST') => ({
    url: () => base + '/daemon/request/' + method, method: () => verb, postDataJSON: () => data,
  });
  const hit = req => targetRead(req, origin, target);
  assert.ok(hit(request('org.network', { org: target.org })));
  assert.ok(hit(request('orgfs.members', { spaceId: target.spaceId })));
  for (const req of [request('org.network', source), request('orgfs.members', source), request('org.list', target),
    request('org.network', target, origin, 'GET'), request('org.network', target, 'https://other.invalid')]) {
    assert.equal(hit(req), false);
  }
});

test('one failed read cannot settle concurrent requests or substitute for a visible switch rejection', () => {
  const one = {}, two = {};
  const attempted = new Set([one, two]);
  const message = '切换到测试切换空间失败，已保留原组织';
  const rejected = (failed, current, before = []) =>
    switchRejected(attempted, new Set(failed), before, current, '测试切换空间');
  assert.ok(rejected([one, two], [message]));
  assert.ok(rejected([one, two], ['切换组织失败，请稍后重试']));
  for (const failed of [[], [one], [one, {}]]) assert.equal(rejected(failed, [message]), false);
  assert.equal(switchRejected(new Set(), new Set(), [], [message], '测试切换空间'), false);
  assert.equal(rejected([one, two], []), false);
});

test('old notices, other organizations, unrelated failures and pending work are not a terminal result', () => {
  const dropped = new Set([{}]);
  const rejected = (current, before = []) => switchRejected(dropped, dropped, before, current, '测试切换空间');
  assert.equal(rejected(['组织切换失败'], ['组织切换失败']), false);
  const alert = '无法切换组织，请核对账号和设备状态后重试。';
  assert.equal(rejected([alert]), true);
  assert.equal(rejected([alert, '正在核对组织成员资格…']), false);
  for (const notice of ['切换到其他组织失败', '组织名册读取失败', '正在切换组织', '切换失败原稿',
    '正在重试，切换组织失败', '切换组织失败，正在重试', '切换组织成功']) {
    assert.equal(rejected([notice]), false);
  }
});

test('a rejected switch retains its original selection before Escape and when opened again', async () => {
  for (const open of [true, false]) {
    const order = [];
    let visible = open;
    await confirmOriginal({
      visible: async () => visible,
      selected: async () => { assert.ok(visible); order.push('checked'); },
      close: async () => { assert.ok(visible); visible = false; order.push('escape'); },
      open: async () => { assert.ok(!visible); visible = true; order.push('open'); },
    });
    assert.deepEqual(order, [...(open ? ['checked', 'escape'] : []), 'open', 'checked', 'escape']);
    assert.equal(visible, false);
  }
});

test('a changed original selection stops recovery before Escape and reports only a fixed stage', async () => {
  const error = new Error('private marker');
  error.name = 'TimeoutError';
  const logs = [];
  let closed = false;
  await assert.rejects(() => confirmOriginal({
    visible: async () => true,
    selected: async () => { throw error; },
    close: async () => { closed = true; },
    open: () => assert.fail(),
  }, (...args) => logs.push(args)), failure => failure === error);
  assert.equal(closed, false);
  assert.deepEqual(logs, [['F05.03 recovery failed at', 'selection before Escape']]);
});

test('the same dropped request method cannot be retried, including before a rejection appears', () => {
  const read = method => ({ url: () => 'https://isolated.invalid/daemon/request/' + method });
  const first = read('org.network');
  const second = read('orgfs.members');
  for (const requests of [[first], [second], [first, second]]) assert.ok(noRepeatedRead(new Set(requests)));
  for (const requests of [[], [first, read('org.network')], [second, first, read('orgfs.members')]]) {
    assert.equal(noRepeatedRead(new Set(requests)), false);
  }
});

test('only the exact draft sent by its original member to the original group may be delivered', () => {
  const write = { from: source.from, conversationId: source.conversationId, message: 'draft' };
  assert.ok(matchesWrite(write, source, 'draft'));
  assert.ok(matchesWrite({ message: 'draft', conversationId: source.conversationId }, source, 'draft'));
  assert.equal(matchesWrite({ ...write, org: target.org }, source, 'draft'), false);
  for (const change of [{ from: 'user:other' }, { conversationId: 'other' }, { message: 'changed' }]) {
    assert.equal(matchesWrite({ ...write, ...change }, source, 'draft'), false);
  }
});
