import assert from 'node:assert/strict';

export function isOrgRead(origin, method, url) {
  return method === 'POST' && url === new URL('/daemon/request/org.list', origin).href;
}

export function checkAccount(account, status, agents) {
  assert.ok(status.authenticated === true && status.deviceReady === true &&
    status.initialized === true && !status.loginExpired);
  assert.ok(status.owner === account && status.username === account);
  const matches = agents.filter(agent => agent.main === true);
  assert.equal(matches.length, 1);
  const [main] = matches;
  assert.ok(main.uri && main.agentId && main.owner?.replace(/^user:/, '') === account);
  return [main.uri, main.agentId];
}

export function checkOrganizations(result, group) {
  assert.ok(Array.isArray(result?.orgs));
  assert.equal(result.orgs.length, group ? 1 : 0);
  if (!group) return;
  const [row] = result.orgs;
  assert.ok(row.org === group.org && row.spaceId === group.spaceId && row.name === group.name);
  assert.ok(row.current === true && row.role === 'owner');
}

export function checkSelection(actual, group) {
  const retry = group === 'offline';
  const join = group === null;
  assert.deepEqual(actual, { retry, join, current: retry || join ? null : group.org });
}

export function checkThread(before, after, methods) {
  assert.ok(before.length <= 1);
  assert.deepEqual(after, before);
  checkNoWrites(methods);
}

export function checkNoWrites(methods) {
  assert.ok(!methods.some(method => [
    'message.send', 'conversations.create', 'conversations.post', 'org.use', 'org.join', 'org.create',
  ].includes(method)));
}
