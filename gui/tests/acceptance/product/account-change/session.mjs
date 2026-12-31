/** One private daemon, GUI host, browser context and socket for all three attempts. */
import assert from 'node:assert/strict';
import { readFile, realpath } from 'node:fs/promises';
import { join, resolve, sep } from 'node:path';
import { launchBrowser } from '../../support/browser.mjs';
import {
  assertPrivateHandoff, assertPrivateHandoffPath, captureProcess, launch, stopChild, waitForStartup,
} from '../../support/cli.mjs';
import { ipcCall } from '../../support/daemon.mjs';
import { cleanEnvironment, MOBE, prepareRoot, PYTHON, waitFor } from '../../support/home.mjs';
import { changeAccount } from './change.mjs';

let input = '';
for await (const chunk of process.stdin) input += chunk;
const { root, ca, issuer, username, other, mode } = JSON.parse(input);
assert.ok(mode === 'change' || mode === 'logout');
const exercise = mode === 'change' ? changeAccount : (await import('../confirm-logout/confirm.mjs')).confirmLogout;
const ipc = (method, params = {}) => ipcCall(join(root, 'state', 'daemon.sock'), method, params);
const proof = { mode };

async function open(context, host) {
  const { payload, line } = await waitForStartup(host, captureProcess(host));
  assert.equal(payload.backend_driver, 'daemon');
  assert.equal(payload.mode, 'normal');
  assert.equal(payload.live_source, false);
  assert.ok((await realpath(payload.handoff_path)).startsWith(await realpath(root) + sep));
  await assertPrivateHandoffPath(root, payload.handoff_path);
  const url = (await readFile(payload.handoff_path, 'utf8')).trim();
  assertPrivateHandoff(payload, line, payload.handoff_path, url);
  const local = new URL(url);
  assert.equal(local.protocol, 'http:');
  assert.equal(local.hostname, '127.0.0.1');
  assert.ok(local.port && !local.username && !local.password);
  await context.route(address => ![local.origin, issuer].includes(address.origin), route => route.abort());
  const page = await context.newPage();
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 45_000 });
  return page;
}

async function run() {
  assert.equal(resolve(process.env.MOBE_BIN), resolve(MOBE));
  assert.match(issuer, /^https:\/\/127\.0\.0\.1:\d+$/);
  assert.equal(await realpath(root), await realpath(process.env.HOME));
  assert.equal(await realpath(root), await realpath(process.env.TMPDIR));
  assert.ok((await realpath(ca)).startsWith(await realpath(root) + sep));
  await prepareRoot(root);
  const env = cleanEnvironment(root);
  delete env.MOBE_USER_ID;
  Object.assign(env, {
    SSL_CERT_FILE: ca, MOBE_GUI_BACKEND_DRIVER: 'daemon', MOBE_SERVICE_AUTOINSTALL: '0',
    MOBE_DAEMON_AUTOSTART: '0', MOBE_DAEMON_IDLE_SECONDS: '900',
  });
  assert.equal(env.MOBE_NETWORK_ISOLATED, '1');
  const daemon = launch(PYTHON, ['-m', 'tests.support.org_registry_claim', 'daemon', 'run', '--json'],
    { env, stdio: 'ignore' });
  let host;
  let browser;
  try {
    await waitFor(async () => {
      assert.equal(daemon.exitCode, null);
      return (await ipc('ping').catch(() => null))?.phase === 'bootstrap';
    }, 'isolated daemon', 45_000);
    browser = await launchBrowser();
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 }, ignoreHTTPSErrors: true, serviceWorkers: 'block',
    });
    context.setDefaultTimeout(18_000);
    host = launch(MOBE, ['gui', '--no-open', '--json', '--port', '0'], { env, stdio: ['ignore', 'pipe', 'pipe'] });
    const page = await open(context, host);
    await Promise.race([
      exercise({ page, ipc, issuer, username, other, proof }),
      new Promise((_, reject) => {
        setTimeout(() => reject(new Error('account flow timeout')), mode === 'logout' ? 360_000 : 205_000).unref();
      }),
    ]);
  } catch (error) {
    proof.failureSite = error.stack?.match(/(?:workspace|change|session|confirm|receipt)\.mjs:\d+:\d+/)?.[0];
    proof.timeout = error.name === 'TimeoutError';
    proof.assertion = error instanceof assert.AssertionError;
    proof.interrupted = true;
  } finally {
    try {
      await browser?.close();
    } finally {
      try {
        await stopChild(host);
      } finally {
        await stopChild(daemon);
      }
    }
  }
}

await run();
process.stdout.write(JSON.stringify(proof));
