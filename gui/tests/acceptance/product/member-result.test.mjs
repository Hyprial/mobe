import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test, vi } from 'vitest';
import { MOBE } from '../support/home.mjs';
import { observedProduct, runObservedSteps } from './daily-result.mjs';
import { answer, authorText, followUp, preserved, verifyThread } from './post-room.mjs';
import { from } from './journey.mjs';
import * as notices from './notices.mjs';

const steps = ['action', 'outcome', 'recovery'];
const unavailable = () => { throw new Error('IPC org.list timed out'); };
const failure = () => assert.fail('different account');
const timeout = () => { throw Object.assign(new Error('not found'), { name: 'TimeoutError' }); };
const strict = () => { throw new Error('locator.click: Error: strict mode violation: two buttons'); };
const run = (exercise, initial = 'PPP') => {
  const verdicts = initial.split('');
  const recorder = {
    block(name) {
      const i = steps.indexOf(name);
      if (verdicts[i] !== 'F') verdicts[i] = 'B';
    },
    async check(name, inspect) {
      try {
        await inspect();
        return true;
      } catch (error) {
        if (!(error instanceof assert.AssertionError || error.name === 'TimeoutError')) throw error;
        verdicts[steps.indexOf(name)] = 'F';
        return false;
      }
    },
  };
  return runObservedSteps(recorder, exercise).then(() => verdicts.join(''));
};

test('fixture failure and browser failure remain distinct from transport interruption', async () => {
  assert.equal(await run(unavailable), 'BBB');
  assert.equal(await run(unavailable, 'PPF'), 'BBF');
  assert.equal(await run(failure), 'FBB');
  assert.equal(await run(timeout), 'FBB');
  assert.equal(await run(strict), 'FBB');
});

for (const [index, name] of steps.entries()) test(name + ' records a duplicate control at its own phase', async () => {
  for (const error of [strict, timeout, failure]) {
    const actual = await run(async ({ check }) => {
      assert.equal(await check(name, error), false);
    });
    assert.equal(actual, 'PPP'.slice(0, index) + 'F' + 'PPP'.slice(index + 1));
  }
  assert.equal(await run(({ check }) => check(name, unavailable)), 'BBB');
});

test('an interrupted cleanup does not erase a confirmed failure', async () => {
  assert.equal(await run(async ({ check }) => {
    await check('outcome', strict);
    unavailable();
  }), 'BFB');
});

for (const [index, name] of steps.entries()) test(name + ' refuses an unexpected daemon application failure', async () => {
  for (const code of ['CONVERSATION_NOT_MEMBER', 'ORG_SPACE_NOT_JOINED', 'PERMISSION_DENIED']) {
    const denied = () => { throw new Error(JSON.stringify({ message: 'test', code })); };
    assert.equal(await run(denied), 'FBB');
    assert.equal(await run(({ check }) => check(name, denied)), 'PPP'.slice(0, index) + 'F' + 'PPP'.slice(index + 1));
  }
  for (const message of ['IPC message.send closed before response', 'IPC message.send timed out', 'relay missing']) {
    assert.equal(await run(({ check }) => check(name, () => { throw new Error(message); })), 'BBB');
  }
});

test('a CLI membership failure is distinct from a missing local relay', () => {
  for (const line of ['ScenarioFailure: denied', '_service_grant_scenario.PhaseFailure: join failed',
    '__main__.ScenarioFailure', 'AssertionError: failure']) {
    assert.equal(notices.fixtureFailure(line, false), true);
  }
  assert.equal(notices.fixtureFailure('  raise ScenarioFailure(...)', false), false);
  assert.equal(notices.fixtureFailure('Unavailable: relay unavailable', true), false);
  assert.equal(notices.fixtureFailure('__main__.Unavailable: wrong installation', false), false);
});

for (const [name, message, outcome] of [
  ['catalogue violation', '{"code":"DAEMON_ERROR","message":"bad feed result"}', 'FAIL'],
  ['permission denied', '{"code":"CONVERSATION_NOT_MEMBER"}', 'FAIL'],
  ['transport interruption', 'IPC feed.blocks.get timed out', 'BLOCKED'],
]) test('the product report survives a feed ' + name, async () => {
  const dir = await mkdtemp(join(tmpdir(), 'observed-result-'));
  const path = join(dir, 'result.json');
  const code = 'F24.02';
  vi.stubEnv('MOBE_BIN', MOBE);
  vi.stubEnv('MOBE_PRODUCT_RESULTS', path);
  vi.stubEnv('MOBE_PRODUCT_REQUEST', JSON.stringify({ token: 'isolated', batch: 'local', sha: 'a'.repeat(40), cases: { [code]: steps } }));
  try {
    await observedProduct(code, async ({ check }) => {
      await check('action', async () => true);
      await check('outcome', async () => { throw new Error(message); });
      await check('recovery', async () => true);
    });
    const report = JSON.parse(await readFile(path, 'utf8'));
    assert.equal(report.results[code].outcome, outcome);
    if (outcome === 'FAIL') assert.deepEqual(report.results[code], { action: 'PASS', outcome: 'FAIL', recovery: 'PASS' });
    assert.ok(!JSON.stringify(report).includes(message));
  } finally {
    vi.unstubAllEnvs();
    await rm(dir, { recursive: true, force: true });
  }
});

for (const index of [0, 1, 2]) test('missing or ambiguous withdrawal history fails outcome at depth ' + index, async () => {
  const ids = { parent: 'p', child: 'c' };
  const rows = [
    { messageId: 'source', message: authorText, author: from, kind: 'recap', published: false },
    { messageId: 'p', message: followUp, replyTo: { messageId: 'source', from, excerpt: authorText } },
    { messageId: 'c', message: answer, replyTo: { messageId: 'p', from, excerpt: followUp } },
  ].map(row => ({ ...row, from, conversationId: 'g.room' }));
  const posts = [{ conversationId: 'g.room', blockId: 'source' }];
  const session = { posts, call: async () => ({ entries: rows }), chat: unavailable };
  await verifyThread(session, ids, false);
  await verifyThread({ posts, call: async () => ({ entries: [{ ...rows[0], published: true, publishedBy: from }, ...rows.slice(1)] }) }, ids, true);
  const replace = change => rows.map((row, i) => i === index ? { ...row, ...change } : row);
  const samples = [rows.filter((_, i) => i !== index), rows.concat(rows[index]), replace({ message: 'other' }), null];
  samples.push(replace({ from: 'user:other' }), replace({ conversationId: 'g.other' }));
  if (index) {
    const original = rows[index].replyTo;
    for (const replyTo of [undefined, null, {}, { ...original, messageId: 'other' },
      { ...original, from: 'user:other' }, { ...original, excerpt: 'misquoted' }]) samples.push(replace({ replyTo }));
  } else samples.push(replace({ author: 'user:other' }), replace({ published: true }), replace({ kind: 'chat' }));
  for (const entries of samples) {
    const changed = { ...session, call: async () => ({ entries }) };
    assert.equal(await run(({ check }) => check('outcome', () => preserved(changed, ids))), 'PFP');
  }
});

for (const depth of [0, 1, 2]) {
  test('the installed quote journey records an invalid initial link at depth ' + depth, async () => {
    const dir = await mkdtemp(join(tmpdir(), 'quote-link-'));
    const code = 'F26.02';
    const rows = [
      { message: followUp, messageId: 'p', replyTo: { messageId: 'source', from, excerpt: authorText } },
      { message: answer, messageId: 'c', replyTo: { messageId: 'p', from, excerpt: followUp } },
      { message: authorText, messageId: 'source', author: from, publishedBy: from, kind: 'recap', published: true },
    ].map(row => ({ ...row, from, conversationId: 'g.thread' }));
    const original = rows[depth];
    const peer = vi.fn();
    const card = {
      click: async () => {}, waitFor: async () => {}, fill: async value => { card.value = value; },
      inputValue: async () => card.value, getByLabel: () => card, filter: () => card, locator: () => card,
      getByRole: (_, options) => options.name === '续写' ? { click: async () => { card.value = ''; } } : card,
    };
    let entries;
    const chat = vi.fn(() => assert.fail('invalid history reached the chat'));
    const session = {
      posts: [{ conversationId: 'g.thread', blockId: 'source' }], cards: [card], chat, call: async () => ({ entries }),
    };
    vi.stubEnv('MOBE_BIN', MOBE);
    vi.stubEnv('MOBE_PRODUCT_REQUEST', JSON.stringify({ token: 'local', batch: 'local', sha: 'a'.repeat(40), cases: { [code]: steps } }));
    vi.doMock('./post-room.mjs', async original => ({ ...await original(), room: visit => visit(session) }));
    vi.doMock('./shared-post.mjs', () => ({ sharedPost: peer }));
    try {
      const others = rows.filter(row => row !== original);
      const changes = [
        { message: 'wrong' }, { from: 'user:other' }, { conversationId: 'g.other' },
        ...(depth === 2 ? [{ author: 'user:other' }, { publishedBy: 'user:other' }, { kind: 'chat' }, { published: false }]
          : [{ replyTo: undefined }, { replyTo: { ...original.replyTo, messageId: 'other' } },
            { replyTo: { ...original.replyTo, from: 'user:other' } }, { replyTo: { ...original.replyTo, excerpt: 'misquoted' } }]),
      ];
      const samples = [others, rows.concat({ ...original, message: 'unrelated' }), rows.concat(original),
        ...changes.map(change => others.concat({ ...original, ...change }))];
      for (const [n, sample] of samples.entries()) {
        entries = sample;
        const path = join(dir, n + '.json');
        vi.stubEnv('MOBE_PRODUCT_RESULTS', path);
        vi.resetModules();
        await import('./feed-quote.mjs');
        const report = JSON.parse(await readFile(path, 'utf8'));
        assert.deepEqual(report.results[code], { action: 'FAIL', outcome: 'BLOCKED', recovery: 'BLOCKED' });
        assert.equal(chat.mock.calls.length, 0);
        assert.equal(peer.mock.calls.length, 0);
      }
    } finally {
      vi.doUnmock('./post-room.mjs');
      vi.doUnmock('./shared-post.mjs');
      vi.unstubAllEnvs();
      vi.resetModules();
      await rm(dir, { recursive: true, force: true });
    }
  });
}
