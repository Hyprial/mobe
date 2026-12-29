import assert from 'node:assert/strict';
import test from 'node:test';
import * as evidence from './evidence.mjs';
import { isDenied, isOriginalSeat, matchesConfirmation, checkedRoster, disambiguated, withdrawn } from './evidence.mjs';

const group = { org: 'group-a', id: 'group', join: 'first' };
const actor = { account: 'two', device: 'd2' };
const seat = { account: 'user:two', conversationId: 'group', joinId: 'first',
  organization: 'group-a', available: true, phase: 'member' };

test('a stale or other admission cannot prove the original group is still accessible', () => {
  assert.ok(isOriginalSeat([seat], group, actor));
  for (const change of [{ account: 'user:other' }, { organization: 'group-b' }, { joinId: 'new' },
    { phase: 'removed' }, { available: false }, { conversationId: 'other' }]) {
    assert.equal(isOriginalSeat([{ ...seat, ...change }], group, actor), false);
  }
  assert.equal(isOriginalSeat([], group, actor), false);
  assert.equal(isOriginalSeat([seat, seat], group, actor), false);
});

test('a matching display name needs two separate named accounts and devices', () => {
  const first = { ...actor, displayName: '同名' };
  const other = { account: 'three', device: 'd3', displayName: '同名' };
  assert.ok(disambiguated(first, other));
  for (const change of [{ account: actor.account }, { device: actor.device }, { displayName: '' }, { displayName: 'other' }]) {
    assert.equal(disambiguated(first, { ...other, ...change }), false);
  }
});

test('a missing or stale roster cannot stand in for authoritative removal', () => {
  const members = ['one', 'two'].map(user => ({ user: 'user:' + user, space_id: 'a' }));
  const check = reply => checkedRoster(reply, 'a', ['one', 'two']);
  check({ members });
  for (const reply of [null, { members, identityError: 'ROSTER_CHANGED' }, { members: [] },
    { members: [members[0], members[0]] }, { members: [...members, { user: 'user:three', space_id: 'a' }] },
    { members: [members[0], { ...members[1], space_id: 'b' }] }]) {
    assert.throws(() => check(reply), assert.AssertionError);
  }
});

test('only the selected account and the last preview may be confirmed', () => {
  const params = { org: group.org, user: 'user:two', operationId: 'latest', deviceIds: ['d2'], confirmed: true };
  const matches = row => matchesConfirmation(row, group.org, actor, 'latest');
  assert.ok(matches(params));
  for (const change of [{ org: 'group-b' }, { user: 'user:other' }, { operationId: 'earlier' },
    { deviceIds: ['d3'] }, { deviceIds: ['d2', 'd3'] }, { confirmed: false }, { unexpected: true }]) {
    assert.equal(matches({ ...params, ...change }), false);
  }
});

test('denial must identify the removed group, not an unavailable or different resource', () => {
  const info = { code: 'CONVERSATION_NOT_MEMBER', data: { reason: 'removed', conversationId: group.id } };
  assert.ok(isDenied(info, group.id));
  for (const change of [{ code: 'DAEMON_UNAVAILABLE' }, { code: 'CONVERSATION_NOT_FOUND' },
    { data: { ...info.data, reason: 'left' } }, { data: { ...info.data, conversationId: 'wrong' } }]) {
    assert.equal(isDenied({ ...info, ...change }, group.id), false);
  }
});

test('only explicit withdrawal of an unexpired invitation proves the old link is unusable', () => {
  assert.ok(withdrawn('INVITE_WITHDRAWN', 200, 100));
  for (const code of ['INVITE_CONSUMED', 'INVITE_EXPIRED', 'INVITE_INVALID', 'MEMBER_REVOKED', 'SERVICE_UNAVAILABLE']) {
    assert.equal(withdrawn(code, 200, 100), false);
  }
  assert.equal(withdrawn('INVITE_WITHDRAWN', 100, 100), false);
});

test('only a distinct signed-in observer outside the organization can preview', () => {
  const lab = { peers: [{ account: 'member', device: 'd1', root: 'a' }], org: 'group-a', spaceId: 'a' };
  const visitor = { account: 'visitor', device: 'd2', root: 'b' };
  const login = { authenticated: true, deviceReady: true, owner: 'visitor' };
  const allowed = (user, state, orgs) => evidence.canPreview(lab, user, state, orgs);
  assert.ok(allowed(visitor, login, []));
  for (const field of ['device', 'root', 'account']) {
    const peer = { ...visitor, [field]: lab.peers[0][field] };
    assert.ok(!allowed(peer, { ...login, owner: peer.account }, []));
  }
  for (const change of [{ owner: 'other' }, { loginExpired: true }, { authenticated: false }, { deviceReady: false }]) {
    assert.ok(!allowed(visitor, { ...login, ...change }, []));
  }
  for (const list of [null, [{ org: lab.org }], [{ spaceId: lab.spaceId }]]) assert.ok(!allowed(visitor, login, list));
});

test('bind a fresh v3 preview to the issued organization, version and operation', () => {
  const lab = { org: 'group-a', spaceId: 'a', name: 'target' };
  const issued = { org: lab.org, spaceId: lab.spaceId, link: 'mobe://join#v3.sample',
    deepLink: 'mobe://join#v3.sample', expiresAt: new Date(3000).toISOString() };
  const row = { name: lab.name, spaceId: lab.spaceId, expiresAtMs: 2500, operationId: 'first' };
  assert.ok(evidence.validIssue(lab, issued, 3, 1000));
  assert.ok(!evidence.validIssue(lab, issued, 4, 1000));
  for (const change of [{ deepLink: 'other' }, { org: 'wrong' }, { spaceId: 'wrong' }, { expiresAt: 'invalid' },
    { expiresAt: new Date(1000).toISOString() }]) {
    assert.ok(!evidence.validIssue(lab, { ...issued, ...change }, 3, 1000));
  }
  const valid = (value, previous) => evidence.validPreview(lab, value, 3000, 1000, previous);
  assert.ok(valid(row));
  assert.ok(!valid(row, 'first'));
  for (const change of [{ name: 'other' }, { spaceId: 'wrong' }, { expiresAtMs: 3001 }, { expiresAtMs: 999 },
    { operationId: '' }, { operationId: null }]) assert.ok(!valid({ ...row, ...change }));
});

test('a recovery read outage blocks only that observation and cannot mask refusals or program errors', async () => {
  const blocked = [];
  const observe = error => evidence.observeRecovery('retained', () => Promise.reject(error),
    (...args) => blocked.push(args));
  await observe(new Error(JSON.stringify({ code: 'SERVICE_UNAVAILABLE', message: 'private' })));
  await observe(new Error('IPC orgfs.members timed out'));
  assert.equal(blocked.length, 2);
  assert.ok(blocked.every(([phase, label]) => phase === 'recovery' && label.includes('retained')));
  assert.ok(!JSON.stringify(blocked).includes('private'));
  await assert.rejects(observe(new Error(JSON.stringify({ code: 'CONVERSATION_NOT_MEMBER' }))), assert.AssertionError);
  const fault = new TypeError('unrelated');
  await assert.rejects(observe(fault), error => error === fault);
  assert.equal(blocked.length, 2);
});
