import assert from 'node:assert/strict';

export function targetsRoster(request, endpoint, spaceId) {
  return request.url() === endpoint && request.method() === 'POST' && request.postDataJSON()?.spaceId === spaceId;
}

export function assertRoster(rows, spaceId, accounts) {
  assert.ok(Array.isArray(rows) && rows.every(row => row.space_id === spaceId));
  const users = rows.map(row => row.user).sort();
  assert.deepEqual(users, accounts.map(account => 'user:' + account).sort());
}

export function assertVerifiedRoster(response, spaceId, accounts) {
  assert.ok(!response.identityError);
  assertRoster(response.members, spaceId, accounts);
  const ids = response.members.map(row => row.uidRef);
  assert.ok(ids.every(id => /^u\.(?:ou_[0-9a-f]{16,64}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/.test(id)));
  assert.equal(new Set(ids).size, accounts.length);
}

export function assertNoWrites(methods) {
  const reads = new Set(['org.list', 'org.network', 'orgfs.members', 'orgfs.spaces', 'orgfs.status',
    'orgfs.ls', 'orgfs.stat', 'orgfs.read', 'orgfs.watch', 'orgfs.trash', 'agent.org.list']);
  assert.deepEqual(methods.filter(method => /^(org|orgfs|agent\.org)\./.test(method) && !reads.has(method)), []);
}

export function assertSafe(methods, enabled, confirmations) {
  assert.equal(enabled, 0);
  assert.equal(confirmations, 0);
  assertNoWrites(methods);
}
