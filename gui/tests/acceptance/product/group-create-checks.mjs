import assert from 'node:assert/strict';

function checkMembers(result, owner, target) {
  assert.equal(result?.ok, true);
  assert.ok(Array.isArray(result.members));
  const expected = target ? [owner, target] : [owner];
  assert.deepEqual(result.members.map(row => row.memberId).sort(), expected.sort());
  for (const row of result.members) assert.equal(row.manager, row.memberId === owner);
}

export function verifyCreation(events, { group, opened, title, org, names }) {
  const owner = 'user:' + names[0];
  const target = 'user:' + names[1];
  const writes = events.filter(event => event.method !== 'get');
  assert.deepEqual(writes.map(event => event.method), ['create', 'members.add']);
  const [create, add] = writes;
  assert.ok(create.start > 0 && create.end > create.start && add.start > create.end && add.end > add.start);
  assert.equal(create.params.title, title);
  assert.deepEqual(create.params.members, []);
  assert.ok(create.params.idempotencyKey && add.params.idempotencyKey);
  assert.notEqual(create.params.idempotencyKey, add.params.idempotencyKey);
  checkMembers(create.result, owner);
  const root = create.result.conversationId;
  assert.ok(typeof root === 'string' && root && root !== group);
  assert.equal(create.result.groupId, root);
  assert.equal(create.result.createdBy, owner);
  assert.equal(create.result.title, title);
  assert.equal(add.params.conversationId, root);
  assert.equal(add.params.member, 'org/' + encodeURIComponent(org) + '/' + target);
  checkMembers(add.result, owner, target);
  assert.ok(add.result.entryId);
  assert.equal(add.result.conversationId, root);
  const read = events.findLast(event => event.method === 'get' && event.start > add.end
    && event.params.conversationId === root && event.end > event.start);
  assert.ok(read, '添加后没有重新读取原群');
  checkMembers(read.result, owner, target);
  assert.equal(read.result.conversationId, root);
  assert.equal(read.result.groupId, root);
  assert.equal(read.result.title, title);
  assert.equal(read.result.createdBy, owner);
  assert.equal(read.result.self, owner);
  assert.equal(read.result.canManageMembers, true);
  assert.equal(opened, root);
  return root;
}

export function observeCreation(page) {
  const events = new Map();
  let confirmed = false;
  let order = 0;
  function started(request) {
    const match = /\/daemon\/request\/conversations\.(create|members\.add|members\.remove|get)$/.exec(request.url());
    if (!match) return;
    events.set(request, { method: match[1], start: confirmed ? ++order : 0, params: request.postDataJSON() });
  }
  function completed(request) {
    const event = events.get(request);
    if (event) event.end = ++order;
  }
  function noWrites() {
    assert.ok([...events.values()].every(event => event.method === 'get'), '确认建群之前不应建群或增删成员');
  }
  page.on('request', started);
  page.on('requestfinished', completed);
  return {
    noWrites,
    confirm() { noWrites(); confirmed = true; },
    async verify(expected) {
      const decoded = new Set();
      for (;;) {
        const rows = [...events.entries()].filter(([request, event]) => event.start && event.end && !decoded.has(request));
        if (!rows.length) return verifyCreation([...events.values()], expected);
        await Promise.all(rows.map(async ([request, event]) => {
          const response = await request.response();
          const body = response?.ok() ? await response.json().catch(() => null) : null;
          if (body?.ok) event.result = body.result;
          decoded.add(request);
        }));
      }
    },
    stop() {
      page.off('request', started);
      page.off('requestfinished', completed);
    },
  };
}
