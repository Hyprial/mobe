import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';
import { test, vi } from 'vitest';
import { identify, verifiedReply, observedUsage, visitWorker, withWorkerModel } from './chat-worker.mjs';

function sample() {
  return {
    actors: [{ actor: 'helper', agentId: 'a.test', uri: 'agent:owner:device:a.test' }],
    targets: [{ agentId: 'a.test', targetUri: 'agent:owner:device:a.test' }],
    users: [{ status: 'local-inbox', targetUri: 'user:owner' }],
  };
}

const resolve = data => identify(data, 'helper', 'agent:owner:device:a.test', 'user:owner');

test('only the launched worker and paired local inbox are selected', () => {
  const data = sample();
  data.actors.push({ actor: 'other' });
  data.users.push({ status: 'offline' });
  data.targets.push({ agentId: 'a.other' });
  assert.deepEqual(resolve(data), { inbox: 'user:owner', target: 'agent:owner:device:a.test' });
});

for (const key of ['actors', 'users', 'targets']) {
  test('missing or duplicate ' + key + ' cannot start the exchange', () => {
    const data = sample();
    data[key].push({ ...data[key][0] });
    assert.throws(() => resolve(data), assert.AssertionError);
    data[key] = [];
    assert.throws(() => resolve(data), assert.AssertionError);
  });
}

for (const [key, field] of [
  ['actors', 'uri'], ['actors', 'actor'], ['actors', 'agentId'], ['targets', 'targetUri'],
  ['targets', 'agentId'], ['users', 'status'], ['users', 'targetUri'],
]) {
  test('unrelated ' + key + ' ' + field + ' is rejected', () => {
    const data = sample();
    data[key][0][field] = 'different';
    assert.throws(() => resolve(data), assert.AssertionError);
  });
}

test('a failed delivery, absent acknowledgment or different parent cannot count as an answer', () => {
  const reply = { id: 'r', original: 'm', ack: true };
  assert.equal(verifiedReply({ reply }, 'm'), reply);
  for (const value of [{ failed: true, reply }, {}, { reply: null },
    ...[{ ack: false }, { id: 'm' }, { id: '' }, { original: 'other' }].map(delta => ({ reply: { ...reply, ...delta } }))]) {
    assert.throws(() => verifiedReply(value, 'm'), assert.AssertionError);
  }
});

test('only a count from the local scripted provider can document this controlled exchange', () => {
  const usage = { model: 'mobe-e2e-local/e2e-model', requests: 3 };
  assert.equal(observedUsage(usage), usage);
  for (const requests of [0, -1, undefined, 3.5, '3', Infinity]) {
    assert.throws(() => observedUsage({ ...usage, requests }), assert.AssertionError);
  }
  assert.throws(() => observedUsage({ ...usage, model: 'external' }), assert.AssertionError);
  assert.throws(() => observedUsage(null), assert.AssertionError);
});

const scenario = vi.hoisted(() => ({}));
vi.mock('../support/home.mjs', () => ({
  cleanEnvironment: () => ({}), prepareRoot: () => {}, prepareDaemonHome: () => {},
  OWNER: 'user', pairedUserId: () => 'owner', REPO_ROOT: 'fixture', PYTHON: 'test',
  withRoot: (_, operation) => operation('temporary'),
}));
vi.mock('../support/cli.mjs', () => ({
  launch: () => scenario.child, stopChild: () => {},
}));
vi.mock('./journey.mjs', () => ({
  daemonVisit: async (_, options, run) => {
    const rows = sample();
    rows.users[0].targetUri = 'user:u.owner';
    const ipc = async (method, params) => method === 'agent.list' ? { agents: rows.actors } :
      { targets: params.kind === 'agent' ? rows.targets : rows.users };
    try {
      return await run(ipc, {});
    } finally {
      scenario.events.push('daemon exited');
    }
  },
  inBrowser: ({ visit }) => visit({}),
}));
vi.mock('../support/browser.mjs', () => ({
  launchBrowser: () => ({ close: async () => {} }),
}));

async function attempt(start, faultyCleanup, visit = () => assert.fail('unexpected browser visit'), run = visitWorker) {
  const child = Object.assign(new EventEmitter(), { stdout: new PassThrough() });
  scenario.child = child;
  const events = scenario.events = [];
  const emit = reply => child.stdout.write(JSON.stringify(reply) + '\n');
  emit({ ready: true, env: { MAGPIE_ADDR: 'isolated' } });
  child.stdin = {
    write(line, done) {
      const { action } = JSON.parse(line);
      events.push(action);
      if (action === 'start') emit(start);
      if (action === 'reply') emit({ failed: true, action });
      if (action === 'stop') emit({ stopped: !faultyCleanup });
      done();
    },
    end() {
      events.push('close');
      child.stdout.end();
      child.emit('close', faultyCleanup ? 1 : 0);
    },
  };
  await run('helper', () => assert.fail('unexpected missing tools'), visit);
}

test('workspace approval starts with the isolated model available and no previous worker session', async () => {
  await attempt(null, false, async ({ root, ipc }) => {
    assert.equal(root, 'temporary');
    assert.equal((await ipc('agent.list')).agents[0].actor, 'helper');
    scenario.events.push('inspect');
  }, withWorkerModel);
  assert.deepEqual(scenario.events, ['inspect', 'daemon exited', 'close']);
});

for (const failed of [false, true]) {
  test('invalid model binding stops the worker before the daemon, including cleanup failure ' + failed, async () => {
    const error = await attempt({ action: 'start', failed: true }, failed).catch(cause => cause);
    assert.deepEqual(scenario.events, ['start', 'stop', 'daemon exited', 'close']);
    assert.ok(error instanceof assert.AssertionError);
    assert.match(error.message, /worker start/);
  });

  test('reply errors cannot be overwritten by a later stop or close error ' + failed, async () => {
    const start = { actor: 'agent:owner:device:a.test' };
    const run = () => attempt(start, failed, worker => worker.reply({ mid: 'q' }));
    await assert.rejects(run, assert.AssertionError);
    assert.deepEqual(scenario.events, ['start', 'reply', 'stop', 'daemon exited', 'close']);
  });
}

test('a cleanup failure must fail an otherwise successful run', async () => {
  await assert.rejects(() => attempt({ actor: 'agent:owner:device:a.test' }, true, () => true), assert.AssertionError);
  assert.deepEqual(scenario.events, ['start', 'stop', 'daemon exited', 'close']);
});
