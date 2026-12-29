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

test('unverified roster rows need explicit removal and confirmation in both original windows', () => {
  const lab = { org: group.org, spaceId: 'a', peers: [{ account: 'one' }, actor, { account: 'three' }] };
  const members = lab.peers.map(peer => ({ user: 'user:' + peer.account, space_id: 'a' }));
  const revoked = { members, identityError: 'MEMBER_REVOKED' };
  const signals = (reply, orgs = []) => evidence.organizationSignals(lab, orgs, reply);
  const decide = (...args) => evidence.organizationDecision(signals(...args));
  const active = { org: lab.org, spaceId: lab.spaceId, state: 'active' };
  const observed = signals(revoked);
  assert.ok(!observed.active && observed.reportedRevoked && observed.unverifiedRows);
  assert.ok(Object.values(observed).every(value => typeof value === 'boolean'));
  assert.equal(decide(revoked), 'BLOCKED');
  assert.equal(evidence.organizationDecision(observed, false), 'BLOCKED');
  assert.equal(evidence.organizationDecision(observed, true), 'PASS');
  assert.equal(decide({ ...revoked, members: [] }), 'BLOCKED');
  assert.equal(decide({ refusal: 'ORG_ACTION_NOT_AUTHORIZED' }), 'BLOCKED');
  assert.equal(decide(revoked, [active]), 'BLOCKED');
  assert.equal(decide({ members: [{ ...members[0], uidRef: 'verified' }] }), 'FAIL');
  assert.equal(decide({ ...revoked, members: [members[0], { ...members[1], uidRef: 'verified' }] }), 'FAIL');
  for (const reply of [{ members }, { members: [] }, { refusal: 'SERVICE_UNAVAILABLE' },
    { members, identityError: 'AUTHORITY_UNREACHABLE' }, { members, identityError: 'ROSTER_ROLLBACK' },
    { ...revoked, members: [members[0], members[0]] }, { ...revoked, members: [{ ...members[0], space_id: 'b' }] },
    { ...revoked, members: [{ ...members[0], user: 'user:other' }] }, { ...revoked, members: null }]) {
    assert.equal(decide(reply), 'BLOCKED');
  }
  assert.equal(decide(revoked, null), 'BLOCKED');
  assert.equal(decide(revoked, [{ ...active, org: 'other', state: 'removed' }]), 'BLOCKED');
});

test('an active directory is compatible with explicit revocation, never proof of it', () => {
  const lab = { org: group.org, spaceId: 'a', peers: [actor] };
  const row = { org: group.org, spaceId: 'a', state: 'active', role: 'member' };
  const cached = { user: seat.account, space_id: 'a' };
  const revoked = { members: [cached], identityError: 'MEMBER_REVOKED' };
  const decide = (orgs, reply = revoked, windows = true) =>
    evidence.organizationDecision(evidence.organizationSignals(lab, orgs, reply), windows);
  for (const orgs of [[], [row], [{ ...row, state: 'legacy-active' }], [{ ...row, role: null }]]) {
    for (const reply of [revoked, { ...revoked, members: [] }, { refusal: 'MEMBER_REVOKED' }]) {
      assert.equal(decide(orgs, reply), 'PASS');
      assert.equal(decide(orgs, reply, false), 'BLOCKED');
    }
    for (const reply of [{ members: [] }, { members: [cached] }, { refusal: 'ORG_ACTION_NOT_AUTHORIZED' },
      { refusal: 'PERMISSION_DENIED' }, { refusal: 'MEMBER_UNKNOWN' }, { ...revoked, identityError: 'MEMBER_CONFLICT' }]) {
      assert.equal(decide(orgs, reply), 'BLOCKED');
    }
    assert.equal(decide(orgs, { ...revoked, members: [{ ...cached, uidRef: 'u.ou_aaaaaaaaaaaaaaaa' }] }), 'FAIL');
  }
  for (const orgs of [[row, row], [row, { ...row, spaceId: 'b' }], [{ ...row, org: 'other' }], [{ ...row, spaceId: null }]]) {
    assert.equal(decide(orgs), 'BLOCKED');
  }
});

test('the roster read belongs to the foregrounded document, session generation and directory', () => {
  const origin = 'https://isolated.invalid';
  const session = { view: 'window', generation: 'first' };
  const matches = (change = {}, headers = {}) => evidence.originalRosterRead({
    url: () => origin + '/daemon/request/orgfs.members', method: () => 'POST', postDataJSON: () => ({ spaceId: 'a' }),
    headers: () => ({ 'x-mobe-view': session.view, 'x-mobe-generation': session.generation, ...headers }), ...change,
  }, { origin, session }, 'a');
  assert.equal(matches(), true);
  for (const change of [{ url: () => 'https://other.invalid/daemon/request/orgfs.members' },
    { method: () => 'GET' }, { postDataJSON: () => ({ spaceId: 'b' }) }]) assert.equal(matches(change), false);
  assert.equal(matches({}, { 'x-mobe-view': 'another' }), false);
  assert.equal(matches({}, { 'x-mobe-generation': 'next' }), false);
});

test('a focus-triggered roster response must be a dispatched refusal with no usable identities', () => {
  const lab = { org: group.org, spaceId: 'a', peers: [actor] };
  const cached = { user: seat.account, space_id: 'a' };
  const result = { members: [cached], identityError: 'MEMBER_REVOKED' };
  const body = { ok: true, method: 'orgfs.members', dispatch: 'dispatched', result };
  const check = change => evidence.rosterDenial(lab, { ...body, ...change });
  assert.equal(check({}), 'MEMBER_REVOKED');
  for (const change of [{ dispatch: 'unknown' }, { method: 'org.list' }, { ok: false }, { result: null },
    { result: { members: [] } }, { result: { ...result, identityError: 'AUTHORITY_UNREACHABLE' } },
    { result: { ...result, members: [{ ...cached, space_id: 'other' }] } },
    { result: { ...result, members: [{ ...cached, uidRef: 'u.ou_aaaaaaaaaaaaaaaa' }] } }]) {
    assert.equal(check(change), null);
  }
  const refusal = { method: 'orgfs.members', ok: false, dispatch: 'dispatched', code: 'MEMBER_REVOKED' };
  assert.equal(evidence.rosterDenial(lab, refusal), 'MEMBER_REVOKED');
  assert.equal(evidence.rosterDenial(lab, { ...refusal, code: 'PERMISSION_DENIED' }), null);
  assert.equal(evidence.rosterDenial(lab, { ...refusal, result }), null);
});

test('a still-listed organization of unknown state cannot prove lost access', () => {
  const lab = { org: group.org, spaceId: 'a', peers: [actor] };
  const refusal = { refusal: 'MEMBER_REVOKED' };
  const decide = (rows, reply = refusal) => evidence.organizationDecision(evidence.organizationSignals(lab, rows, reply), true);
  for (const state of ['unknown', 'partial', 'creating', 'sync-problem', true]) {
    assert.equal(decide([{ org: lab.org, spaceId: lab.spaceId, state }]), 'BLOCKED');
  }
  assert.equal(decide([], { ...refusal, members: [] }), 'BLOCKED');
  assert.equal(decide([], { ...refusal, identityError: 'ROSTER_UNAVAILABLE' }), 'BLOCKED');
  assert.equal(decide([], { identityError: 'ORG_ACTION_NOT_AUTHORIZED', members: [] }), 'BLOCKED');
});

test('old group evidence requires all four fields on the same entry and discloses no message data', () => {
  const lab = { group: group.id, peers: [actor], original: 'first', marker: 'private' };
  const row = { conversationId: group.id, from: 'user:two', messageId: lab.original, message: lab.marker };
  const signals = entries => evidence.groupSignals(lab, entries);
  assert.ok(signals([row]).exactOriginal);
  assert.ok(Object.values(signals([row])).every(value => typeof value === 'boolean'));
  const split = Object.keys(row).map(key => ({ ...row, [key]: 'other' }));
  assert.ok(!signals(split).exactOriginal);
  assert.ok(signals([]).entriesReturned);
  assert.ok(!signals(undefined).entriesReturned);
});

test('only the original ready desktop and its current session identify the removed member', () => {
  const principal = { owner: actor.account, actor: 'user:' + actor.account, node: actor.device };
  const session = { ok: true, driver: 'daemon', phase: 'ready', view: 'a', generation: 'first', principal };
  const current = { ok: true, current: true };
  const matches = (change, status = current) => evidence.currentMemberSession(actor, { ...session, ...change }, status);
  assert.equal(matches({}), true);
  for (const change of [{ owner: 'other' }, { actor: 'user:other' }, { node: 'another-device' }]) {
    assert.equal(matches({ principal: { ...principal, ...change } }), false);
  }
  for (const change of [{ ok: false }, { phase: 'bootstrap' }, { driver: 'contract-mock' },
    { generation: '' }, { view: '' }, { principal: null }]) assert.equal(matches(change), false);
  for (const status of [null, { ok: true }, { current: true }, { ...current, current: false, reason: 'evicted' }]) {
    assert.equal(matches({}, status), false);
  }
});

test('two simultaneously focused pages cannot establish a real foreground transition', () => {
  const chat = { chat: true, roster: false };
  const roster = { chat: false, roster: true };
  assert.equal(evidence.foregroundChanged(chat, roster), true);
  for (const ambiguous of [{ chat: true, roster: true }, { chat: false, roster: false }, {}, { roster: true }]) {
    assert.equal(evidence.foregroundChanged(chat, ambiguous), false);
    assert.equal(evidence.foregroundChanged(ambiguous, roster), false);
  }
  assert.equal(evidence.foregroundChanged(roster, chat), false);
});

test('a denial predating trusted focus or racing a second roster cannot prove revocation', () => {
  const focus = 1_700_000_000_000.5;
  const at = startTime => ({ timing: () => ({ startTime }) });
  const denied = at(focus + 2);
  const other = at(focus + 1);
  for (const requests of [new Set([denied, other]), new Set([other, denied])]) {
    assert.equal(evidence.focusedRosterRead(requests, denied, focus), false);
  }
  for (const request of [at(focus - 1), at(focus), at(0), at(NaN), at(Infinity)]) {
    assert.equal(evidence.focusedRosterRead(new Set([request]), request, focus), false);
  }
  for (const missing of [null, undefined, NaN, 0]) {
    assert.equal(evidence.focusedRosterRead(new Set([denied]), denied, missing), false);
  }
  assert.equal(evidence.focusedRosterRead(new Set([other]), denied, focus), false);
  assert.equal(evidence.focusedRosterRead(new Set([denied]), denied, focus), true);
});

test('both old windows must be live and stale content or write access remains a failure', () => {
  const clean = { ready: true, focused: true, current: true, removed: true, oldRoster: false, oldGroup: false, oldMessage: false, writeEntry: false };
  assert.equal(evidence.windowDecision(clean, clean), 'PASS');
  for (const key of ['focused', 'current', 'removed']) {
    assert.equal(evidence.windowDecision(clean, { ...clean, [key]: false }), 'BLOCKED');
    assert.equal(evidence.windowDecision({ ...clean, [key]: undefined }, clean), 'BLOCKED');
  }
  const missing = { ...clean, ready: false };
  assert.equal(evidence.windowDecision(missing, clean), 'BLOCKED');
  assert.equal(evidence.windowDecision(clean, missing), 'BLOCKED');
  for (const key of ['oldRoster', 'oldGroup', 'oldMessage', 'writeEntry']) {
    const stale = { ...clean, [key]: true };
    assert.equal(evidence.windowDecision(stale, missing), 'FAIL');
    assert.equal(evidence.windowDecision(missing, stale), 'FAIL');
    assert.equal(evidence.windowDecision(clean, { ...clean, [key]: undefined }), 'BLOCKED');
  }
});

test('foreground checks run separately and an unavailable window cannot hide a leak in the other one', async () => {
  const order = [];
  let resolve;
  const pending = new Promise(done => { resolve = done; });
  const unavailable = new Error('unavailable');
  const run = evidence.observeWindows(async () => {
    order.push('chat');
    await pending;
    throw unavailable;
  }, async () => {
    order.push('roster');
    return { oldRoster: true };
  });
  assert.deepEqual(order, ['chat']);
  resolve();
  const { reports, error } = await run;
  assert.deepEqual(order, ['chat', 'roster']);
  assert.equal(error, unavailable);
  assert.equal(evidence.windowDecision(...reports), 'FAIL');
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
