import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const root = resolve(fileURLToPath(new URL('../../..', import.meta.url)));
const script = await import('../../../scripts/ci/check_gui_request_architecture.mjs');
const baseline = join(root, 'scripts/ci/gui-request-architecture-baseline.json');

function fixture() {
  const directory = mkdtempSync(join(tmpdir(), 'gui-request-architecture-'));
  mkdirSync(join(directory, 'contract/daemon-request'), { recursive: true });
  writeFileSync(join(directory, 'contract/daemon-request/openapi.json'), JSON.stringify({
    'x-mobe-methods': [
      { name: 'agent.list', mutates: false },
      { name: 'agent.create', mutates: true },
      { name: 'message.send.key_lookup', mutates: false },
    ],
  }));
  return directory;
}

function write(root, relative, text) {
  const path = join(root, relative);
  mkdirSync(join(path, '..'), { recursive: true });
  writeFileSync(path, text);
  return path;
}

function kinds(report) {
  return report.violations.map(row => row.kind);
}

test('registered generated calls and key lookup do not raise method findings', () => {
  const repo = fixture();
  write(repo, 'gui/src/features/demo.ts', `
export async function action(client) {
  await client.agent.list({});
  await client.message.send.keyLookup({ text: 'x', idempotencyKey: 'k' });
}
`);
  const report = script.scan(repo);
  assert.equal(kinds(report).includes('undeclared-method'), false);
  assert.equal(kinds(report).includes('dynamic-method'), false);
});

test('fanout loops unknown methods direct network and storage are findings', () => {
  const repo = fixture();
  write(repo, 'gui/src/features/demo.ts', `
export async function action(client, method, targets) {
  for (const name of targets) await client.agent.create({ name });
  await client.agent.list({});
  await transport.invoke(method, {});
  await fetch('/private-business');
  new WebSocket('ws://private-business');
  new XMLHttpRequest();
  new EventSource('/private-events');
  globalThis.localStorage.setItem('business', 'state');
}
`);
  const report = script.scan(repo);
  for (const kind of ['request-fanout', 'request-in-loop', 'dynamic-method', 'transport-bypass', 'direct-network', 'browser-storage']) {
    assert.ok(kinds(report).includes(kind), kind);
  }
  assert.equal(report.summary['direct-network'], 4);
});

test('unknown literal wrapper methods and undeclared server business modules are findings', () => {
  const repo = fixture();
  write(repo, 'gui/src/features/demo.ts', `
import { callAgentMethod } from './client';
export async function action(client) {
  return callAgentMethod('agent.destroyEverything', client?.agent?.destroyEverything, {});
}
`);
  write(repo, 'gui/server/setup/service.mjs', 'export const prepare = async () => true;\n');
  const report = script.scan(repo);
  assert.ok(kinds(report).includes('undeclared-method'));
  assert.ok(kinds(report).includes('server-business-module'));
});

test('generic transport and sibling methods are not false method or fanout findings', () => {
  const repo = fixture();
  write(repo, 'gui/src/client/transport.ts', `
export async function invoke(method, payload) {
  return transport.invoke(method, payload);
}
`);
  write(repo, 'gui/src/features/demo.ts', `
export function createApi(client) {
  return {
    list() { return client.agent.list({}); },
    create(name) { return client.agent.create({ name }); },
  };
}
`);
  const report = script.scan(repo);

  assert.equal(kinds(report).includes('dynamic-method'), false);
  assert.equal(kinds(report).includes('transport-bypass'), false);
  assert.equal(kinds(report).includes('request-fanout'), false);
});

test('a function is named by its property, assignment or variable, and a callback counts for its caller', () => {
  const repo = fixture();
  write(repo, 'gui/src/features/demo.ts', `
export function createApi(client, retry) {
  const ports = {};
  ports.read = async () => client.agent.list({});
  ports.write = async () => client.agent.create({});
  const twice = async () => { await client.agent.list({}); await client.agent.create({}); };
  return {
    ports,
    twice,
    list: async () => client.agent.list({}),
    create: (async name => client.agent.create({ name })),
    async poll() { while (true) await retry(() => client.agent.list({})); },
    async both() { await retry(() => client.agent.list({})); await retry(() => client.agent.create({})); },
  };
}
`);
  const report = script.scan(repo);
  assert.deepEqual(report.findings, [
    { kind: 'request-fanout', path: 'gui/src/features/demo.ts', subject: 'createApi.both', count: 2 },
    { kind: 'request-fanout', path: 'gui/src/features/demo.ts', subject: 'createApi.twice', count: 2 },
    { kind: 'request-in-loop', path: 'gui/src/features/demo.ts', subject: 'createApi.poll', count: 1 },
  ]);
});

test('splitting one operation into local arrow functions does not hide its requests', () => {
  const repo = fixture();
  write(repo, 'gui/src/features/demo.tsx', `
export async function submit(client) {
  const read = () => client.agent.list({});
  const write = () => client.agent.create({});
  await read();
  await write();
}
export function Page({ client }) {
  const load = async () => { await client.agent.list({}); };
  const add = async () => { await client.agent.create({}); };
  useEffect(() => { void load(); void add(); }, []);
  return null;
}
export function createPorts(client) {
  const list = () => client.agent.list({});
  const create = () => client.agent.create({});
  return { list, create };
}
`);
  assert.deepEqual(script.scan(repo).findings.map(row => [row.kind, row.subject, row.count]), [
    ['request-fanout', 'Page', 2], ['request-fanout', 'submit', 2],
  ]);
});

test('a lookup in a local collection is not a request, but the same path on another field is', () => {
  const repo = fixture();
  const body = field => `
export class Demo {
  private readonly agent = ${field};
  pick() { this.agent.list({}); this.agent.create({}); }
}
`;
  write(repo, 'gui/src/features/demo.ts', body('new Map()'));
  assert.deepEqual(script.scan(repo).findings, []);
  write(repo, 'gui/src/features/demo.ts', body('client.agent'));
  assert.deepEqual(kinds(script.scan(repo)), ['request-fanout']);
  write(repo, 'gui/src/features/demo.ts', `
export class Demo {
  private agent = new Map();
  private transport = new Map();
  bind(client) { this.agent = client.agent; }
  pick() { this.agent.list({}); this.agent.create({}); }
  send() { this.transport.invoke('agent.list', {}); }
}
`);
  assert.deepEqual(kinds(script.scan(repo)), ['request-fanout', 'transport-bypass']);
});

test('a reviewed exception covers only the reviewed calls and must stay in use', () => {
  const repo = fixture();
  const store = (key, value) => `window.localStorage.setItem(${key}, ${value});\n`;
  const reviewed = store('THEME_STORAGE_KEY', 'preference');
  write(repo, 'gui/src/app/theme.tsx', reviewed);
  assert.deepEqual(script.scan(repo).findings, []);
  for (const text of [reviewed + reviewed, store("'mobe.session'", 'token')]) {
    write(repo, 'gui/src/app/theme.tsx', text);
    assert.deepEqual(kinds(script.scan(repo)), ['browser-storage']);
  }
  assert.ok(script.scan(repo).unusedExceptions.includes('gui/src/app/theme.tsx window.localStorage.setItem'));
  for (const exception of script.REVIEWED_EXCEPTIONS) assert.ok(exception.reason.length > 0);
  assert.deepEqual(script.scan(root).unusedExceptions, []);
});

test('server tests and declaration files are outside production source findings', () => {
  const repo = fixture();
  write(repo, 'gui/server/live/service.test.mjs', 'export const testOnly = true;\n');
  write(repo, 'gui/server/live/index.d.mts', 'export declare const value: string;\n');
  const report = script.scan(repo);

  assert.equal(kinds(report).includes('server-business-module'), false);
});

test('baseline growth is rejected and shrink requires a ledger update', () => {
  const repo = fixture();
  const source = write(repo, 'gui/src/features/demo.ts', 'client.agent.list({});\n');
  const path = join(repo, script.BASELINE_RELATIVE_PATH);
  assert.equal(script.writeBaseline(repo, path).status, 'PASS');
  assert.equal(script.check(repo, path).status, 'PASS');
  writeFileSync(source, 'client.agent.list({});\nclient.agent.create({});\n');
  const report = script.check(repo, path);
  assert.equal(report.status, 'FAIL');
  assert.ok(kinds(report).includes('request-fanout'));
  assert.ok(kinds(report).includes('new-architecture-finding'));
  assert.equal(script.writeBaseline(repo, path).status, 'FAIL');
  writeFileSync(source, 'client.agent.list({});\n');
  assert.equal(script.writeBaseline(repo, path).status, 'PASS');
  assert.equal(script.check(repo, path).status, 'PASS');
});

test('base comparison rejects growth even when the head ledger is edited', () => {
  const repo = fixture();
  const source = write(repo, 'gui/src/features/demo.ts', 'client.agent.list({});\n');
  const path = join(repo, script.BASELINE_RELATIVE_PATH);
  script.writeBaseline(repo, path);
  const git = (...args) => execFileSync('git', ['-C', repo, ...args], {
    env: {
      ...process.env,
      GIT_AUTHOR_NAME: 'gui-request-architecture',
      GIT_AUTHOR_EMAIL: 'gui-request-architecture@example.invalid',
      GIT_COMMITTER_NAME: 'gui-request-architecture',
      GIT_COMMITTER_EMAIL: 'gui-request-architecture@example.invalid',
    },
    stdio: ['ignore', 'ignore', 'pipe'],
  });
  git('init', '-q');
  git('add', '.');
  git('commit', '-qm', 'base');
  writeFileSync(source, 'client.agent.list({});\nglobalThis.localStorage.setItem("x", "y");\n');
  writeFileSync(path, JSON.stringify(script._baselineDocument(script.scan(repo).findings), null, 2) + '\n');
  const report = script.check(repo, path, { baseRef: 'HEAD' });
  assert.equal(report.status, 'FAIL');
  assert.ok(kinds(report).includes('base-architecture-growth'));
  assert.ok(kinds(report).includes('ledger-growth'));
});

test('the real repository has retired server business modules without growing the baseline', () => {
  const report = script.check(root, baseline, { baseRef: 'HEAD' });
  assert.equal(report.status, 'PASS', JSON.stringify(report.violations));
  assert.ok(report.summary['request-fanout'] > 0);
  assert.equal(report.summary['server-business-module'] ?? 0, 0);
  const entries = JSON.parse(readFileSync(baseline, 'utf8')).findings;
  assert.ok(entries.every(entry => !/^gui\/server\/(auth|setup|live)\//u.test(entry.path)));
});

test('a reviewed baseline can first-seed only on a protected base', () => {
  const repo = fixture();
  write(repo, 'gui/src/features/demo.ts', 'client.agent.list({});\n');
  const git = (...args) => execFileSync('git', ['-C', repo, ...args], {
    env: {
      ...process.env,
      GIT_AUTHOR_NAME: 'gui-request-architecture',
      GIT_AUTHOR_EMAIL: 'gui-request-architecture@example.invalid',
      GIT_COMMITTER_NAME: 'gui-request-architecture',
      GIT_COMMITTER_EMAIL: 'gui-request-architecture@example.invalid',
    },
    stdio: ['ignore', 'ignore', 'pipe'],
  });
  git('init', '-q');
  git('add', '.');
  git('commit', '-qm', 'base without architecture ledger');
  const path = join(repo, script.BASELINE_RELATIVE_PATH);
  script.writeBaseline(repo, path);
  const reviewedDigest = script._digest(path);

  const missing = script.check(repo, path, { baseRef: 'HEAD', baseBranch: 'dev', reviewedDigest });
  assert.equal(missing.status, 'FAIL');
  assert.ok(kinds(missing).includes('missing-base-ledger'));

  const seeded = script.check(repo, path, { baseRef: 'HEAD', baseBranch: 'dev', allowFirstSeed: true, reviewedDigest });
  assert.equal(seeded.status, 'PASS', JSON.stringify(seeded.violations));
  assert.equal(seeded.firstSeedUsed, true);

  const wrongBranch = script.check(repo, path, { baseRef: 'HEAD', baseBranch: 'feature', allowFirstSeed: true, reviewedDigest });
  assert.equal(wrongBranch.status, 'FAIL');
  assert.ok(kinds(wrongBranch).includes('missing-base-ledger'));

  const invalidBase = script.check(repo, path, { baseRef: 'does-not-exist', baseBranch: 'dev', allowFirstSeed: true, reviewedDigest });
  assert.equal(invalidBase.status, 'FAIL');
  assert.ok(kinds(invalidBase).includes('invalid-base-ref'));
});
