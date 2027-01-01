import assert from 'node:assert/strict';
import test from 'node:test';
import { checkAccount, checkOrganizations, checkSelection, checkThread, isOrgRead } from './observations.mjs';

const account = 'owner-a';
const group = { name: '测试组', org: 'group-a', spaceId: 'a', current: true, role: 'owner' };
const agent = { owner: account, main: true, agentId: 'first', uri: 'agent:local:first' };

test('only an actual POST to this desktop organization listing is disconnected', () => {
  const local = 'http://localhost:48000';
  const url = local + '/daemon/request/org.list';
  assert.ok(isOrgRead(local, 'POST', url));
  assert.ok(!isOrgRead(local, 'GET', url));
  assert.ok(!isOrgRead(local, 'POST', url.replace('48000', '48001')));
  assert.ok(!isOrgRead(local, 'POST', url + '.other'));
});

test('identity and current personal assistant cannot come from another account', () => {
  const status = { owner: account, username: account, authenticated: true, deviceReady: true, initialized: true };
  const read = (state, agents) => checkAccount(account, state, agents);
  assert.deepEqual(read(status, [agent]), [agent.uri, agent.agentId]);
  for (const change of [{ loginExpired: true }, { owner: 'wrong' }, { username: 'wrong' },
    { authenticated: false }, { initialized: false }, { deviceReady: false }]) {
    assert.throws(() => read({ ...status, ...change }, [agent]), assert.AssertionError);
  }
  for (const wrong of [[], [agent, agent], [{ ...agent, owner: 'wrong' }], [{ ...agent, main: false }]]) {
    assert.throws(() => read(status, wrong), assert.AssertionError);
  }
});

test('one local organization is checked by ID, role and selection, with no fallback to name', () => {
  checkOrganizations({ orgs: [group] }, group);
  checkOrganizations({ orgs: [] }, null);
  for (const change of [{ current: false }, { org: 'other' }, { spaceId: 'other' },
    { name: '其他组' }, { role: 'member' }]) {
    assert.throws(() => checkOrganizations({ orgs: [{ ...group, ...change }] }, group), assert.AssertionError);
  }
  for (const rows of [[], [group, group]]) {
    assert.throws(() => checkOrganizations({ orgs: rows }, group), assert.AssertionError);
  }
  for (const result of [{}, { orgs: null }, { orgs: [group] }]) {
    assert.throws(() => checkOrganizations(result, null), assert.AssertionError);
  }
});

test('reading failure cannot become an empty organization choice or reuse a previous selection', () => {
  const retry = { retry: true, join: false, current: null };
  const empty = { retry: false, join: true, current: null };
  const selected = { retry: false, join: false, current: group.org };
  checkSelection(retry, 'offline');
  checkSelection(empty, null);
  checkSelection(selected, group);
  for (const wrong of [empty, selected, { ...retry, join: true }, { ...retry, current: group.org }]) {
    assert.throws(() => checkSelection(wrong, 'offline'), assert.AssertionError);
  }
  assert.throws(() => checkSelection(selected, null), assert.AssertionError);
  assert.throws(() => checkSelection({ ...selected, current: 'other' }, group), assert.AssertionError);
});

test('returning through the avatar never creates or switches a direct thread', () => {
  checkThread([], [], []);
  checkThread(['same'], ['same'], []);
  for (const rows of [[], ['other'], ['same', 'extra']]) {
    assert.throws(() => checkThread(['same'], rows, []), assert.AssertionError);
  }
  for (const method of ['message.send', 'conversations.create', 'conversations.post', 'org.use', 'org.join', 'org.create']) {
    assert.throws(() => checkThread([], [], [method]), assert.AssertionError);
  }
});
