import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtemp, readFile, readdir, rm, stat } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { test } from 'vitest';
import {
  ProbeFailure,
  buildSyntheticV1Address,
  chromiumEnvironment,
  joinedResultMatches,
  launchOwnedBrowser,
  parseBridgeInput,
  registryStopReason,
  runProbe,
  validateBridgeInput,
} from '../org/staging-org-request.mjs';

const ENTRYPOINT = resolve(process.cwd(), 'tests/acceptance/org/staging-org-request.mjs');
const ORG_ID = '12345678-1234-4234-8234-123456789abc';
const ADDRESS_FIELDS = {
  authorityServerPublic: `nodekey:${'01'.repeat(32)}`,
  issuer: 'https://issuer.example.invalid',
  mailboxId: 'abcdefghijklmnopqrstuv',
  orgId: ORG_ID,
};
const ORG_ADDRESS = `mobe-org:v2:${Buffer.from(JSON.stringify(ADDRESS_FIELDS), 'utf8').toString('base64url')}`;
const GRANT_A = 'a'.repeat(32);
const GRANT_B = 'b'.repeat(32);

function config(mode = 'build') {
  return {
    mode,
    authorityLaunchUrl: `http://127.0.0.1:43101/#grant=${GRANT_A}`,
    joinerLaunchUrl: `http://localhost:43102/#grant=${GRANT_B}`,
    orgName: 'Research Display / group-run-owned-acl',
    orgId: ORG_ID,
    orgAddress: ORG_ADDRESS,
  };
}

function expectedV1() {
  const payload = JSON.stringify({
    authorityServerPublic: ADDRESS_FIELDS.authorityServerPublic,
    issuer: ADDRESS_FIELDS.issuer,
    mailboxId: ADDRESS_FIELDS.mailboxId,
    org: 'Research Display / group-run-owned-acl',
  });
  return `mobe-org:v1:${Buffer.from(payload, 'utf8').toString('base64url')}`;
}

test('bridge input accepts only the exact six-field bounded contract and derives the legacy control offline', () => {
  for (const mode of ['build', 'live-source']) {
    const parsed = validateBridgeInput(config(mode));
    assert.equal(parsed.config.mode, mode);
    assert.deepEqual(parsed.addressFields, ADDRESS_FIELDS);
    assert.equal(buildSyntheticV1Address(parsed.config.orgName, parsed.addressFields), expectedV1());
    assert.deepEqual(parseBridgeInput(JSON.stringify(config(mode))), parsed);
  }

  const badCases = [
    null,
    [],
    { ...config(), extra: 'not-allowed' },
    { ...config(), mode: 'dev' },
    { ...config(), authorityLaunchUrl: config().joinerLaunchUrl },
    { ...config(), authorityLaunchUrl: `https://127.0.0.1:43101/#grant=${GRANT_A}` },
    { ...config(), authorityLaunchUrl: `http://example.invalid/#grant=${GRANT_A}` },
    { ...config(), authorityLaunchUrl: 'http://127.0.0.1:43101/' },
    { ...config(), authorityLaunchUrl: `http://user:pass@127.0.0.1:43101/#grant=${GRANT_A}` },
    { ...config(), joinerLaunchUrl: `http://localhost:43102/?x=1#grant=${GRANT_B}` },
    { ...config(), orgName: '' },
    { ...config(), orgName: 'bad\nname' },
    { ...config(), orgId: ORG_ID.toUpperCase() },
    { ...config(), orgAddress: `${ORG_ADDRESS}=` },
    { ...config(), orgAddress: `mobe-org:v2:${Buffer.from(JSON.stringify({ ...ADDRESS_FIELDS, orgId: '12345678-1234-1234-8234-123456789abc' })).toString('base64url')}` },
  ];
  for (const candidate of badCases) assert.throws(() => validateBridgeInput(candidate), ProbeFailure);
  assert.throws(() => parseBridgeInput('{"mode":'), ProbeFailure);
  assert.throws(() => parseBridgeInput(JSON.stringify(config()).slice(0, -1) + ',"extra":1}'), ProbeFailure);
});

test('registry classification requires exact public evidence', () => {
  assert.equal(registryStopReason('org.request', { ok: false, code: 'ORG_REGISTRY_UNAVAILABLE' }), 'registry_unavailable');
  assert.equal(registryStopReason('org.request', { ok: false, code: 'REGISTRY_UNAVAILABLE' }), 'registry_unavailable');
  assert.equal(registryStopReason('org.request', {
    ok: false,
    code: 'DAEMON_ERROR',
    message: 'organization registry failed (ORG_REGISTRY_UNAVAILABLE: server-error)',
  }), 'registry_unavailable');
  assert.equal(registryStopReason('org.request', {
    ok: false,
    code: 'DAEMON_ERROR',
    message: 'org.request handler raised an undeclared error code',
  }), 'registry_outcome_unknown');
  assert.equal(registryStopReason('org.create', {
    ok: false,
    code: 'unavailable',
    data: { leg: 'org-registry-claim' },
  }), 'registry_outcome_unknown');
  for (const [method, body] of [
    ['org.list', { ok: false, code: 'DAEMON_ERROR', message: 'org.list handler raised an undeclared error code' }],
    ['org.request', { ok: false, code: 'DAEMON_ERROR', message: 'org.request handler raised an undeclared error code: detail' }],
    ['org.request', { ok: false, code: 'DAEMON_ERROR', message: 'upstream body echoed ORG_REGISTRY_UNAVAILABLE' }],
    ['org.create', { ok: false, code: 'unavailable', data: { leg: 'tailnet-init' } }],
    ['org.request', { ok: true, result: {} }],
  ]) assert.equal(registryStopReason(method, body), null);
});

test('join success requires the exact committed group and UUID', () => {
  assert.equal(joinedResultMatches(config(), {
    org: `group-${ORG_ID}`,
    spaceId: ORG_ID,
    steps: [],
  }), true);
  assert.equal(joinedResultMatches(config(), { org: 'group-run-owned', spaceId: ORG_ID }), false);
  assert.equal(joinedResultMatches(config(), { org: `group-${ORG_ID}`, spaceId: '12345678-1234-4234-8234-123456789abd' }), false);
  assert.equal(joinedResultMatches(config(), null), false);
});

test('Chromium receives only bounded process settings and loopback proxy exclusions', () => {
  const env = chromiumEnvironment({
    PATH: '/bin',
    HOME: '/isolated/home',
    PLAYWRIGHT_BROWSERS_PATH: '/isolated/browsers',
    MOBE_BROWSER_EXECUTABLE: '/isolated/chromium',
    MOBE_STAGING_ACCOUNTS_JSON: 'synthetic-account-secret',
    HARNESS_SESSION_TOKEN: 'synthetic-session-secret',
    HTTPS_PROXY: 'http://proxy.invalid',
    NO_PROXY: 'example.invalid',
  });
  assert.equal(env.PATH, '/bin');
  assert.equal(env.HOME, '/isolated/home');
  assert.equal(env.PLAYWRIGHT_BROWSERS_PATH, '/isolated/browsers');
  assert.equal(env.MOBE_BROWSER_EXECUTABLE, '/isolated/chromium');
  assert.equal(env.NO_PROXY, '127.0.0.1,localhost,::1');
  assert.equal(env.no_proxy, '127.0.0.1,localhost,::1');
  assert.equal(JSON.stringify(env).includes('synthetic-account-secret'), false);
  assert.equal(JSON.stringify(env).includes('synthetic-session-secret'), false);
  assert.equal(JSON.stringify(env).includes('proxy.invalid'), false);
});

test('launchServer atomically hands off its real PID before connecting', async () => {
  const root = await mkdtemp(join(tmpdir(), 'mobe-staging-chromium-handoff-'));
  const events = [];
  const endpoint = 'ws://127.0.0.1:45678/private-endpoint';
  const connection = { async close() { events.push(['connection-close']); } };
  const server = {
    process() { return { pid: 424_242 }; },
    wsEndpoint() { return endpoint; },
    async close() { events.push(['server-close']); },
  };
  try {
    const runtime = {
      async launchServer(options) {
        events.push(['launch', options]);
        return server;
      },
      async connect(receivedEndpoint) {
        assert.equal(receivedEndpoint, endpoint);
        assert.equal(await readFile(join(root, 'chromium.pid'), 'ascii'), '424242\n');
        assert.equal((await stat(join(root, 'chromium.pid'))).mode & 0o777, 0o600);
        events.push(['connect']);
        return connection;
      },
    };
    const launched = await launchOwnedBrowser({
      runtime,
      environment: { TMPDIR: root, PATH: '/bin' },
      executablePath: '/synthetic/chromium',
    });
    assert.equal(launched.browser, connection);
    assert.equal(launched.server, server);
    assert.equal(events[0][0], 'launch');
    assert.equal(events[0][1].host, '127.0.0.1');
    assert.equal(events[0][1].executablePath, '/synthetic/chromium');
    assert.equal(events[0][1].headless, true);
    assert.deepEqual(events[1], ['connect']);
    assert.deepEqual(await readdir(root), ['chromium.pid']);
    await launched.browser.close();
    await launched.server.close();
    assert.deepEqual(events.slice(-2), [['connection-close'], ['server-close']]);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test('launchServer is closed when the private PID handoff cannot connect', async () => {
  const root = await mkdtemp(join(tmpdir(), 'mobe-staging-chromium-connect-failure-'));
  const events = [];
  const server = {
    process() { return { pid: 424_243 }; },
    wsEndpoint() { return 'ws://127.0.0.1:45679/private-endpoint'; },
    async close() { events.push(['server-close']); },
  };
  try {
    await assert.rejects(launchOwnedBrowser({
      runtime: {
        async launchServer() { return server; },
        async connect() {
          events.push(['connect']);
          throw new Error('synthetic-connect-failure');
        },
      },
      environment: { TMPDIR: root },
      executablePath: '/synthetic/chromium',
    }));
    assert.deepEqual(events, [['connect'], ['server-close']]);
    assert.equal(await readFile(join(root, 'chromium.pid'), 'ascii'), '424243\n');
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

function fakeBrowser() {
  const events = [];
  return {
    events,
    browser: {
      async newContext(options) {
        events.push(['context', options.viewport.width]);
        return {
          async grantPermissions(_permissions, options) { events.push(['permissions', options.origin]); },
          async close() { events.push(['context-close']); },
        };
      },
      async close() { events.push(['browser-close']); },
    },
    server: { async close() { events.push(['server-close']); } },
  };
}

test('runProbe owns both isolated contexts and Chromium on PASS and registry stop', async () => {
  for (const outcome of ['pass', 'registry']) {
    const owned = fakeBrowser();
    const calls = [];
    const result = await runProbe(config(), {
      launchBrowser: async () => ({ browser: owned.browser, server: owned.server }),
      checkAuthority: async (_context, _input, facts) => {
        calls.push('authority');
        facts.addressMatches = true;
      },
      checkJoin: async (_context, _input, facts) => {
        calls.push('join');
        facts.v1Rejected = true;
        if (outcome === 'registry') throw new ProbeFailure('REGISTRY_OUTCOME_UNKNOWN', 'registry_outcome_unknown');
        facts.joinedExpectedOrg = true;
      },
    });
    if (outcome === 'pass') {
      assert.deepEqual(result, { status: 'PASS', addressMatches: true, v1Rejected: true, joinedExpectedOrg: true });
    } else {
      assert.deepEqual(result, {
        status: 'FAIL',
        code: 'REGISTRY_OUTCOME_UNKNOWN',
        addressMatches: true,
        v1Rejected: true,
        joinedExpectedOrg: false,
        stopReason: 'registry_outcome_unknown',
      });
    }
    assert.deepEqual(calls, ['authority', 'join']);
    assert.deepEqual(owned.events.filter(([event]) => event === 'context').length, 2);
    assert.deepEqual(owned.events.filter(([event]) => event === 'context-close').length, 2);
    assert.deepEqual(owned.events.filter(([event]) => event === 'browser-close').length, 1);
    assert.deepEqual(owned.events.filter(([event]) => event === 'server-close').length, 1);
  }
});

test('runProbe maps pre-launch failure to BLOCKED and post-submit capture failure to registry unknown', async () => {
  const secret = 'synthetic-launch-error-secret';
  const blocked = await runProbe(config(), {
    launchBrowser: async () => { throw new Error(secret); },
  });
  assert.deepEqual(blocked, {
    status: 'BLOCKED', code: 'BROWSER_UNAVAILABLE', addressMatches: false, v1Rejected: false, joinedExpectedOrg: false,
  });
  assert.equal(JSON.stringify(blocked).includes(secret), false);

  const owned = fakeBrowser();
  const failed = await runProbe(config(), {
    launchBrowser: async () => ({ browser: owned.browser, server: owned.server }),
    checkAuthority: async (_context, _input, facts) => { facts.addressMatches = true; },
    checkJoin: async (_context, _input, facts) => {
      facts.v1Rejected = true;
      throw new ProbeFailure('REGISTRY_OUTCOME_UNKNOWN', 'registry_outcome_unknown');
    },
  });
  assert.equal(failed.status, 'FAIL');
  assert.equal(failed.stopReason, 'registry_outcome_unknown');
  assert.equal(owned.events.at(-1)[0], 'server-close');
});

test('runProbe preserves a registry stop when server cleanup also fails', async () => {
  const owned = fakeBrowser();
  owned.server.close = async () => {
    owned.events.push(['server-close']);
    throw new Error('synthetic-server-close-failure');
  };
  const result = await runProbe(config(), {
    launchBrowser: async () => ({ browser: owned.browser, server: owned.server }),
    checkAuthority: async (_context, _input, facts) => { facts.addressMatches = true; },
    checkJoin: async (_context, _input, facts) => {
      facts.v1Rejected = true;
      throw new ProbeFailure('REGISTRY_OUTCOME_UNKNOWN', 'registry_outcome_unknown');
    },
  });
  assert.equal(result.status, 'FAIL');
  assert.equal(result.code, 'REGISTRY_OUTCOME_UNKNOWN');
  assert.equal(result.stopReason, 'registry_outcome_unknown');
  assert.equal(owned.events.filter(([event]) => event === 'browser-close').length, 1);
  assert.deepEqual(owned.events.at(-1), ['server-close']);
});

async function invokeCli(input, env = {}) {
  const root = await mkdtemp(join(tmpdir(), 'mobe-staging-bridge-offline-'));
  try {
    const child = spawn(process.execPath, [ENTRYPOINT], {
      cwd: root,
      env: {
        PATH: process.env.PATH,
        HOME: root,
        TMPDIR: root,
        ...env,
      },
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    let stdout = '';
    let stderr = '';
    child.stdout.setEncoding('utf8');
    child.stderr.setEncoding('utf8');
    child.stdout.on('data', (chunk) => { stdout = `${stdout}${chunk}`.slice(-64_000); });
    child.stderr.on('data', (chunk) => { stderr = `${stderr}${chunk}`.slice(-64_000); });
    child.stdin.end(input);
    const [code, signal] = await new Promise((resolve) => child.once('close', (exitCode, exitSignal) => resolve([exitCode, exitSignal])));
    return { code, signal, stdout, stderr, files: await readdir(root) };
  } finally {
    await rm(root, { recursive: true, force: true });
  }
}

test('CLI invalid input emits one sanitized BLOCKED line, exits zero, and leaves no evidence files', async () => {
  const marker = 'synthetic-private-marker-that-must-not-escape';
  const answer = await invokeCli(JSON.stringify({ ...config(), extra: marker }), {
    MOBE_STAGING_ACCOUNTS_JSON: marker,
  });
  assert.equal(answer.code, 0);
  assert.equal(answer.signal, null);
  assert.equal(answer.stderr, '');
  assert.equal(answer.stdout.endsWith('\n'), true);
  assert.equal(answer.stdout.trim().split('\n').length, 1);
  assert.deepEqual(JSON.parse(answer.stdout), {
    status: 'BLOCKED', code: 'BRIDGE_INPUT_INVALID', addressMatches: false, v1Rejected: false, joinedExpectedOrg: false,
  });
  assert.equal(answer.stdout.includes(marker), false);
  assert.equal(answer.stdout.includes('grant='), false);
  assert.deepEqual(answer.files, []);
});

test('CLI definitive Chromium startup failure is a sanitized BLOCKED result', async () => {
  const answer = await invokeCli(JSON.stringify(config('live-source')), {
    MOBE_BROWSER_EXECUTABLE: '/definitely/missing/chromium',
  });
  assert.equal(answer.code, 0);
  assert.equal(answer.signal, null);
  assert.equal(answer.stderr, '');
  assert.deepEqual(JSON.parse(answer.stdout), {
    status: 'BLOCKED', code: 'BROWSER_UNAVAILABLE', addressMatches: false, v1Rejected: false, joinedExpectedOrg: false,
  });
  assert.equal(answer.stdout.includes('/definitely/missing/chromium'), false);
  assert.equal(answer.stdout.includes(GRANT_A), false);
  assert.equal(answer.stdout.includes(GRANT_B), false);
  assert.equal(answer.stdout.includes(ORG_ADDRESS), false);
  assert.deepEqual(answer.files, []);
});
