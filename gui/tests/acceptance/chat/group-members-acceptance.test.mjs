// @vitest-environment node
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { afterEach, test, vi } from 'vitest';
import { aliases, inOrder, maskPage, openingCard, parseInput, run, safeError } from '../../../scripts/group-members-acceptance.mjs';

const script = fileURLToPath(new URL('../../../scripts/group-members-acceptance.mjs', import.meta.url));
const input = {
  urlA: 'http://localhost:43001/#grant=' + 'a'.repeat(64),
  urlB: 'http://localhost:43002/#grant=' + 'b'.repeat(64),
  nameA: 'first-private', nameB: 'second-private',
  emailA: 'first-private@mail.example.test', emailB: 'second-private@mail.example.test', host: 'runner-private', orgId: 'group-private', groupId: 'g.example00',
  groupTitle: '示例服务群', agentId: 'a.example00', agentName: 'Code', firstItem: '茶杯', secondItem: '雨伞',
  protected: ['first-private', 'second-private', 'issuer.example.test'], video: null, answers: true,
  commit: '0123456789abcdef0123456789abcdef01234567', signInStandIn: true, lateTexts: ['旧页面', '重新打开'],
};

afterEach(() => vi.unstubAllGlobals());

function page(answer) {
  const listeners = {};
  const sent = [];
  const state = { leaks: 0, scan: null };
  const document = {
    title: '', body: { textContent: '' }, documentElement: {}, fields: [],
    querySelectorAll() { return this.fields; },
    addEventListener: (type, listener) => { listeners[type] = listener; },
  };
  vi.stubGlobal('document', document);
  vi.stubGlobal('MutationObserver', class { constructor(scan) { state.scan = scan; } observe() {} });
  vi.stubGlobal('window', {
    fetch: async (_url, init) => { sent.push(init?.body); return answer(); },
    __leak: () => { state.leaks += 1; },
  });
  maskPage({ names: aliases(input), hidden: input.protected });
  listeners.DOMContentLoaded();
  return { state, sent, document, fetch: (...args) => window.fetch(...args) };
}

test('invalid stdin gives exactly one safe BLOCKED object before browser launch', () => {
  for (const text of ['private-malformed', JSON.stringify({ ...input, extra: 'private' }), JSON.stringify(input) + '\n{}',
    'x'.repeat(65537)]) {
    const child = spawnSync(process.execPath, [script], { input: text, encoding: 'utf8', timeout: 10000 });
    assert.equal(child.status, 2);
    assert.equal(child.stderr, '');
    assert.doesNotMatch(child.stdout, /private|grant|localhost/);
    const facts = JSON.parse(child.stdout);
    assert.deepEqual([facts.status, facts.step, facts.video], ['BLOCKED', 'input', false]);
    assert.ok(Object.values(facts.items).every(item => item.status === 'NOT_RUN'));
  }
});

test('input needs two local hosts, two accounts, two items and something to protect', () => {
  assert.equal(parseInput(JSON.stringify(input) + '\n').nameA, input.nameA);
  for (const patch of [{ urlB: input.urlA }, { urlA: input.urlA.replace('localhost', 'example.invalid') },
    { nameB: input.nameA }, { secondItem: input.firstItem }, { protected: [] }, { protected: ['ab'] },
    { video: 'relative' }, { answers: 'yes' }, { signInStandIn: 'yes' }, { lateTexts: ['一条'] }, { commit: '0123456' }, { groupId: 'group' }, { agentId: 'Code' }]) {
    assert.throws(() => parseInput(JSON.stringify({ ...input, ...patch })));
  }
});

test('a browser that does not start is BLOCKED and reports no item', async () => {
  const facts = await run(JSON.stringify(input), async () => { throw new Error('private'); });
  assert.deepEqual([facts.status, facts.step], ['BLOCKED', 'browser']);
  assert.doesNotMatch(JSON.stringify(facts), /private/);
});

test('pages read invented names and daemons receive the real ones', async () => {
  const view = page(() => Response.json({ member: 'user:first-private', other: 'second-private', kept: 'first-private-2',
    email: input.emailB, device: 'Runner-Private' }));
  const response = await view.fetch('/daemon/request/x', { method: 'POST', body: '{"member":"user:alice","text":"malice zhou"}' });
  assert.deepEqual(await response.json(), { member: 'user:zhou', other: 'alice', kept: 'first-private-2', email: 'alice@example.com', device: 'laptop' });
  assert.equal(view.sent[0], '{"member":"user:second-private","text":"malice first-private"}');
});

test('a name split between two stream chunks is still replaced, and lines arrive without waiting for the end', async () => {
  const encoder = new TextEncoder();
  let push;
  const view = page(() => new Response(new ReadableStream({ start(controller) { push = controller; } }),
    { headers: { 'content-type': 'text/event-stream; charset=utf-8' } }));
  const reader = (await view.fetch('/events')).body.pipeThrough(new TextDecoderStream()).getReader();
  push.enqueue(encoder.encode('data: "first-pri'));
  push.enqueue(encoder.encode('vate"\n\n'));
  assert.equal((await reader.read()).value, 'data: "zhou"\n\n');
  push.enqueue(encoder.encode('data: second-private'));
  push.close();
  assert.equal((await reader.read()).value, 'data: alice');
});

test('text, titles and field values that show a protected string are reported', () => {
  const view = page(() => Response.json({}));
  view.document.body.textContent = 'zhou alice Code';
  view.state.scan();
  assert.equal(view.state.leaks, 0);
  view.document.body.textContent = 'x issuer.example.test y';
  view.state.scan();
  view.document.body.textContent = '';
  view.document.fields = [{ value: 'first-private', placeholder: '' }];
  view.state.scan();
  view.document.fields = [{ title: 'on Issuer.Example.Test' }];
  view.state.scan();
  assert.equal(view.state.leaks, 3);
  assert.equal(window.__scan(), true);
});

test('a written error holds no grant and no protected string', () => {
  const text = safeError(new Error(`goto ${input.urlA} First-Private`), input.protected);
  assert.doesNotMatch(text, /grant|aaaa|first-private/i);
  assert.match(text, /goto http/);
});

test('the answer must name both items in the order asked', () => {
  assert.equal(inOrder('1. 茶杯\n2. 雨伞', '茶杯', '雨伞'), true);
  assert.equal(inOrder('1. 雨伞\n2. 茶杯', '茶杯', '雨伞'), false);
  assert.equal(inOrder('1. 茶杯', '茶杯', '雨伞'), false);
});

test('the opening card names the commit and never calls a stand-in the real sign-in service', () => {
  const real = openingCard({ ...input, signInStandIn: false }, 'B');
  const standIn = openingCard(input, 'A');
  for (const card of [real, standIn]) {
    assert.ok(card.includes(input.commit));
    assert.doesNotMatch(card, /private/);
  }
  assert.match(standIn, /登录为替身/);
  assert.doesNotMatch(real, /替身/);
  assert.match(openingCard({ ...input, answers: false }, 'A'), /没有启动 Agent/);
});
