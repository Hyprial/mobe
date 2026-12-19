// @vitest-environment node
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { test } from 'vitest';
import { fileURLToPath } from 'node:url';

const script = fileURLToPath(new URL('../../../scripts/user-dm-acceptance.mjs', import.meta.url));
const input = {
  phase: 'exchange',
  urlA: 'http://localhost:43001/#grant=' + 'a'.repeat(64),
  urlB: 'http://localhost:43002/#grant=' + 'b'.repeat(64),
  uidA: 'u.ou_' + 'a'.repeat(32),
  uidB: 'u.00000000-0000-4000-8000-000000000002',
  nameA: 'first-private', nameB: 'second-private',
  orgId: 'group-00000000-0000-4000-8000-000000000003', orgName: 'private-org',
  bodyA: 'first-body', bodyB: 'second-body', blockedBody: 'blocked-body',
};

test('invalid stdin gives exactly one safe BLOCKED object before browser launch', () => {
  for (const text of ['private-malformed', JSON.stringify({ ...input, phase: 'private' }),
    JSON.stringify(input) + '\n{}', 'x'.repeat(32769)]) {
    const run = spawnSync(process.execPath, [script], { input: text, encoding: 'utf8', timeout: 5000 });
    assert.equal(run.status, 2);
    assert.equal(run.stderr, '');
    assert.doesNotMatch(run.stdout, /private|grant|localhost|body|ou_/);
    assert.equal(run.stdout.split('\n').length, 2);
    const facts = JSON.parse(run.stdout);
    assert.equal(facts.status, 'BLOCKED');
    assert.equal(facts.step, 'input');
    assert.equal(facts.sendRequestsA + facts.sendRequestsB, 0);
    assert.equal(facts.needsDaemonProbe, false);
  }
});

test('rejects ambiguous accounts, malformed UIDs, handoffs and duplicate bodies', async () => {
  const { parseInput } = await import(script);
  const parse = patch => parseInput(JSON.stringify({ ...input, ...patch }) + '\n');
  for (const phase of ['exchange', 'history', 'revoked']) assert.equal(parse({ phase }).phase, phase);
  for (const patch of [
    { uidA: input.uidB }, { uidB: 'user:' + input.uidB }, { uidA: 'u.owner' },
    { nameA: input.nameB }, { orgName: '' }, { bodyA: input.bodyB }, { bodyB: input.blockedBody },
    { urlA: input.urlB }, { urlB: input.urlA.replaceAll('a'.repeat(64), 'b'.repeat(64)) },
    { urlA: input.urlA.replace('localhost', 'example.invalid') },
    { urlA: input.urlA.replace('localhost', 'user@localhost') },
    { urlB: input.urlB.replace('#', '?') }, { urlB: input.urlB + '&grant=extra' },
    { token: 'unexpected' }, { blockedBody: ' x' }, { orgId: '"]' },
  ]) assert.throws(() => parse(patch));
});

test('staging selects managed WebKit explicitly and rejects other overrides', async () => {
  const { run, browserOptions } = await import(script);
  const { webkit } = await import('playwright-core');
  const launches = [];
  for (const browser of [undefined, 'webkit', 'other']) {
    await run(JSON.stringify({ ...input, browser }), async engine => {
      launches.push(engine);
      throw new Error('stop before opening a browser');
    });
  }
  assert.deepEqual(launches, [undefined, 'webkit']);
  const options = await browserOptions('webkit');
  assert.equal(options.runtime, webkit);
  assert.equal(options.executablePath, webkit.executablePath());
});

const from = 'user:' + input.uidA;
const to = 'user:' + input.uidB;
const messageId = 'sample-message';
const conversationId = 'default-conversation';
const params = { to: [to], message: input.bodyA, idempotencyKey: 'sample-operation' };
const delivery = { target: to, messageId, conversationId, accepted: true, queued: true };
const receipt = {
  ok: true, actingPrincipal: from, operationId: params.idempotencyKey,
  messageId, conversationId, deliveries: [delivery],
};

test('acceptance requires the exact request, operation, actor, recipient and positive delivery', async () => {
  const { acceptedId } = await import(script);
  const check = (request, result) => acceptedId(input, 'A', request, result);
  assert.equal(check(params, receipt), messageId);
  for (const patch of [
    { ok: false }, { operationId: 'other' }, { actingPrincipal: to }, { deliveries: [] },
    { deliveries: [{ ...delivery, target: from }] }, { deliveries: [{ ...delivery, accepted: false }] },
    { deliveries: [{ ...delivery, messageId: 'other' }] }, { deliveries: [delivery, delivery] },
  ]) assert.throws(() => check(params, { ...receipt, ...patch }));
  for (const patch of [{ message: input.bodyB }, { to: [to, from] }, { actor: from }]) {
    assert.throws(() => check({ ...params, ...patch }, receipt));
  }
});

test('observed history requires the peer document, exact row, author, recipient and stable id', async () => {
  const { historyId } = await import(script);
  const entry = { kind: 'message', message: input.bodyA, from, to, messageId, conversationId };
  const head = { peer: from, legacyConversationId: conversationId, conversationId: 'c.local' };
  const history = { ok: true, conversationId: 'c.local', legacyConversationId: conversationId, entries: [entry] };
  const check = (entries, heads = [head]) =>
    historyId(input, 'B', 'A', heads, [{ ...history, entries }], messageId);
  assert.equal(check([entry]), messageId);
  assert.equal(check([entry], [{ ...head, peer: to }]), undefined);
  assert.equal(check([entry], [{ ...head, conversationId: 'c.other' }]), undefined);
  for (const patch of [
    { author: to }, { from: to }, { to: from }, { kind: 'recap' }, { message: input.bodyA + '-extra' },
    { messageId: 'other' }, { messageClass: 'system' }, { bodyOmitted: 'expired' },
  ]) assert.throws(() => check([{ ...entry, ...patch }]));
  assert.throws(() => check([entry, { ...entry, messageId: 'other' }]));
});
