import assert from 'node:assert/strict';
import { test } from 'vitest';
import { panelAccess, accessNames, libraryMode, libraryResult, observeSecret } from './library-evidence.mjs';

const name = 'agent.library.list';
const disabled = { name, state: 'unsupported', reason: 'DECLARED_ONLY', callable: false };
const live = { name, state: 'available', callable: true };
const method = { ...live, name: 'agent.list' };
const list = (...rows) => ({ methods: [method, ...rows] });
const agent = { agentId: 'original', uri: 'agent:owner:device:original' };
const read = {
  status: 200, params: { name: agent.agentId }, expectedDigest: 'original', digest: 'original',
  body: { schemaVersion: 1, method: name, requestId: 'first-read', dispatch: 'dispatched', ok: true, result: { items: [], nextCursor: null } },
};
const unavailable = { unavailable: 1, selected: false, settings: true, empty: 0, error: false, ready: false, stale: false };
const empty = { ...unavailable, selected: true, settings: false, unavailable: 0, empty: 1, settingsLink: true };

test('the original daemon and session agree about library access', () => {
  assert.equal(libraryMode(list(disabled), list()), 'unavailable');
  assert.equal(libraryMode(list(disabled), list(disabled)), 'unavailable');
  assert.equal(libraryMode(list(live), list(live)), 'available');
});

for (const [label, backend, session] of [
  ['missing daemon', null, list()],
  ['missing session', list(disabled), null],
  ['empty session', list(disabled), { methods: [] }],
  ['other methods only', list(), list()],
  ['malformed entry', list(null, disabled), list()],
  ['duplicate', list(disabled, disabled), list()],
  ['unknown refusal', list({ ...disabled, reason: 'SERVICE_UNAVAILABLE' }), list()],
  ['unknown session refusal', list(disabled), list({ ...disabled, reason: null })],
  ['missing session method', list(live), list()],
  ['unexpected access', list(disabled), list(live)],
  ['opposite access', list(live), list(disabled)],
  ['duplicate session method', list(live), list(live, live)],
]) test('inconclusive library access: ' + label, () => {
  assert.equal(libraryMode(backend, session), null);
});

test('only a fresh refusal or a proven empty first page confirms the corresponding state', () => {
  assert.equal(libraryResult('unavailable', agent, [], unavailable), 'PASS');
  assert.equal(libraryResult('available', agent, [read], empty), 'PASS');
  assert.equal(libraryResult('available', agent, [{ ...read, params: { name: agent.uri } }], empty), 'PASS');
  assert.equal(libraryResult(null, agent, [], unavailable), 'BLOCKED');
  assert.equal(libraryResult('available', agent, [], empty), 'BLOCKED');
  assert.equal(libraryResult('available', agent, [null], empty), 'BLOCKED');
});

for (const [label, value] of [
  ['read error', { error: true }], ['false success', { ready: true }], ['no new toast', { unavailable: 0 }],
  ['duplicate toast', { unavailable: 2 }], ['wrong tab', { selected: true }], ['left settings', { settings: false }],
  ['claims empty', { empty: 1 }],
]) test('the declared-only method cannot accept ' + label, () => {
  assert.equal(libraryResult('unavailable', agent, [], { ...unavailable, ...value }), 'FAIL');
});

test('a stale message cannot confirm this click, and disabled access must issue no list requests', () => {
  assert.equal(libraryResult('unavailable', agent, [], { ...unavailable, stale: true }), 'BLOCKED');
  assert.equal(libraryResult('unavailable', agent, [read], unavailable), 'FAIL');
  assert.equal(libraryResult('unavailable', agent, [null], unavailable), 'FAIL');
  assert.equal(libraryResult('unavailable', agent, [], empty), 'FAIL');
});

test('only an applicable catalog digest is required and the request id can come from the response header', () => {
  const header = { ...read, body: { ...read.body, requestId: null }, requestIdHeader: 'from-header' };
  assert.equal(libraryResult('available', agent, [header], empty), 'PASS');
  assert.equal(libraryResult('available', agent, [{ ...header, expectedDigest: null, digest: null }], empty), 'PASS');
  assert.equal(libraryResult('available', agent, [{ ...header, requestIdHeader: '' }], empty), 'FAIL');
});

for (const [label, changes] of [
  ['wrong version', { body: { ...read.body, schemaVersion: '1' } }],
  ['wrong method', { body: { ...read.body, method: 'agent.list' } }],
  ['missing identifier', { body: { ...read.body, requestId: '' } }],
  ['wrong identifier type', { body: { ...read.body, requestId: 1 } }],
  ['unknown dispatch', { body: { ...read.body, dispatch: 'unknown' } }],
  ['not dispatched', { body: { ...read.body, dispatch: 'not-dispatched' } }],
  ['missing digest', { digest: undefined }], ['changed digest', { digest: 'next' }],
]) test('an invalid receipt overrides earlier success, pending refresh and uncertain capability: ' + label, () => {
  for (const mode of ['available', null]) {
    const bad = { ...read, ...changes };
    for (const reads of [[read, bad], [bad, null], [null, bad]]) {
      assert.equal(libraryResult(mode, agent, reads, empty, [read]), 'FAIL');
    }
  }
});

for (const [label, changes] of [
  ['wrong agent', { params: { name: 'peer' } }], ['bad limit', { params: { name: agent.agentId, limit: 0 } }],
  ['spoofed filter', { params: { name: agent.agentId, filter: 'empty' } }],
  ['following page', { params: { name: agent.uri, cursor: 'x' } }],
  ['not successful', { status: 502 }], ['remote refusal', { body: { ...read.body, ok: false } }],
  ['missing items', { body: { ...read.body, result: {} } }],
  ['not empty', { body: { ...read.body, result: { items: [{}], nextCursor: null } } }],
  ['next page', { body: { ...read.body, result: { items: [], nextCursor: 'next' } } }],
]) test('empty UI needs evidence from the original Agent: ' + label, () => {
  const invalid = { ...read, ...changes };
  for (const reads of [[invalid], [invalid, read], [read, invalid]]) {
    assert.notEqual(libraryResult('available', agent, reads, empty), 'PASS');
  }
});

test('a read error or another tab cannot confirm an empty library', () => {
  for (const changes of [{ settingsLink: false }, { error: true }, { selected: false }, { unavailable: 1 }, { empty: 0 }, { ready: true }]) {
    assert.equal(libraryResult('available', agent, [read], { ...empty, ...changes }), 'FAIL');
  }
});

const names = { model: 'chosen', platform: 'alpha' };
const shown = { title: ['alpha'], route: ['alpha · 默认路由'], summary: ['Codex · chosen'] };
test('the model and platform are names in their own fields', () => {
  assert.ok(accessNames(names, shown));
  assert.ok(accessNames(names, { ...shown, summary: ['Codex · chosen · 离线'] }));
});

for (const [label, changes] of [
  ['extra platform', { title: ['alpha', 'other'] }], ['prefix', { title: ['alpha-other'] }],
  ['wrong binding', { route: ['another · alpha'] }], ['wrong model', { summary: ['Codex · chosen-2'] }],
  ['error text', { summary: ['Codex · 未选模型 · chosen'] }], ['duplicate model', { summary: ['Codex · chosen', 'Codex · chosen'] }],
]) test('reject unrelated or ambiguous text: ' + label, () => {
  assert.equal(accessNames(names, { ...shown, ...changes }), false);
});

for (const kind of ['text', 'attribute', 'value']) test('a transient exposed ' + kind + ' stays recorded', async () => {
  const guard = observeSecret('private-example');
  const node = document.createElement(kind === 'value' ? 'input' : 'span');
  try {
    document.body.append(node);
    assert.equal(guard.exposed(), false);
    if (kind === 'text') node.textContent = 'private-example';
    if (kind === 'attribute') node.title = 'private-example';
    if (kind === 'value') node.value = 'private-example';
    await new Promise(resolve => requestAnimationFrame(resolve));
    node.remove();
    assert.equal(guard.exposed(), true);
  } finally {
    node.remove();
    guard.stop();
  }
});


test('missing joint evidence blocks but contradictory fields and ambiguous models fail', () => {
  const view = { platform: ['alpha'], model: ['chosen'], credentials: ['网关账号'] };
  assert.equal(panelAccess(names, view), 'PASS');
  assert.equal(panelAccess(names, { ...view, model: [] }), 'BLOCKED');
  for (const change of [
    { model: ['wrong'] }, { model: ['chosen', 'chosen'] }, { platform: ['alpha-2'] },
    { credentials: [] }, { credentials: ['登录信息不可用'] }, { model: [], platform: [] },
  ]) assert.equal(panelAccess(names, { ...view, ...change }), 'FAIL');
});

test('a confirmed wrong result takes precedence over an incomplete request', () => {
  const wrong = { ...read, params: { name: 'other' } };
  for (const reads of [[null, wrong], [wrong, null]]) {
    assert.equal(libraryResult('available', agent, reads, empty), 'FAIL');
  }
});

test('adjacent inline fragments exposing a value remain a failure after removal', async () => {
  const guard = observeSecret('private-example');
  const node = document.createElement('div');
  try {
    node.innerHTML = '<span>private-</span><span>example</span>';
    document.body.append(node);
    for (let i = 0; i < 3; i += 1) await new Promise(resolve => requestAnimationFrame(resolve));
    node.remove();
    assert.equal(guard.exposed(), true);
  } finally {
    node.remove();
    guard.stop();
  }
});

for (const mode of ['available', 'unavailable', null]) {
  test('two selected tabs are contradictory even with capability ' + mode, () => {
    for (const reads of [[], [null], [read]]) {
      assert.equal(libraryResult(mode, agent, reads, { ...empty, settings: true }), 'FAIL');
    }
    assert.equal(libraryResult(mode, agent, [], { ...unavailable, selected: true }), 'FAIL');
  });
}
