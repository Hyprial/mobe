/**
 * #3176. Observe the actual sign-in popup and local daemon independently.
 * The browser can reach only the private GUI and the short-lived device fixture.
 * The child returns booleans only, including when a product expectation fails.
 */
import assert from 'node:assert/strict';
import { readFile, realpath } from 'node:fs/promises';
import { join, resolve, sep } from 'node:path';
import { launchBrowser } from '../support/browser.mjs';
import {
  assertPrivateHandoff, assertPrivateHandoffPath, captureProcess, launch, stopChild, waitForStartup,
} from '../support/cli.mjs';
import { ipcCall } from '../support/daemon.mjs';
import { cleanEnvironment, MOBE, prepareRoot, waitFor } from '../support/home.mjs';
import { nextResponse } from '../org/org-page.mjs';
import { button } from './journey.mjs';

const proof = {};
let input = '';
for await (const chunk of process.stdin) input += chunk;
const { root, issuer, ca, mode, username } = JSON.parse(input);
const read = method => ipcCall(join(root, 'state', 'daemon.sock'), method, {});
const status = () => read('onboarding.status');
const loginState = (state, id) => state.operations.find(op => op.operationId === id && op.kind === 'login')?.state;
const assistant = page => page.locator('.app-frame[data-shell-page="chat"] [data-mobe-card="true"][aria-current="true"]');
const link = page => page.getByRole('link', { name: '打开授权页', exact: true });

async function begin(page, retry = false) {
  if (await button(page, '立即加入').isVisible()) {
    await button(page, '立即加入').click();
    if (retry) proof.welcomeRetry = true;
    await button(page, '去登录').click();
  }
  const [popup, { status: http, body }] = await Promise.all([
    page.context().waitForEvent('page', { timeout: 18_000 }),
    nextResponse(page, 'auth.login.begin', () => button(page, '登录 mobe').click()),
  ]);
  assert.equal(http, 200);
  assert.equal(body.ok, true);
  const { verification, operationId: id } = body.result;
  assert.ok(id && verification.userCode);
  const url = new URL(verification.verificationUri);
  assert.equal(url.origin, issuer);
  assert.equal(url.pathname, '/device');
  assert.equal(url.searchParams.get('user_code'), verification.userCode);
  await popup.waitForURL(url.href);
  await link(page).waitFor();
  assert.equal(await link(page).getAttribute('href'), url.href);
  assert.equal(await popup.locator('#code').innerText(), verification.userCode);
  const state = await status();
  assert.equal(state.authenticated, false);
  assert.equal(loginState(state, id), 'pending');
  return { id, popup, code: verification.userCode, url: url.href };
}

async function decide(popup, accept) {
  await button(popup, accept ? '确认登录' : '取消登录').click();
  await popup.getByText(accept ? 'approved' : 'denied', { exact: true }).waitFor({ timeout: 10_000 });
}

async function unsigned(page, id, expected) {
  const state = await status();
  assert.equal(state.authenticated, false);
  assert.equal(loginState(state, id), expected);
  assert.equal(await assistant(page).count(), 0);
}

async function pendingPoll(page, id) {
  const reply = await page.waitForResponse(response => {
    const req = response.request();
    return new URL(req.url()).pathname === '/daemon/request/auth.operation.get'
      && req.postDataJSON().operationId === id;
  });
  const { ok, result } = await reply.json();
  assert.equal(ok, true);
  assert.equal(result.operation.operationId, id);
  assert.equal(result.operation.state, 'pending');
  await unsigned(page, id, 'pending');
}

async function retire(page, first) {
  if (mode === 'deny') {
    await decide(first.popup, false);
    await waitFor(async () => loginState(await status(), first.id) === 'denied', 'browser refusal');
    await unsigned(page, first.id, 'denied');
    await first.popup.close();
  } else {
    if (mode === 'close') {
      await first.popup.close();
      assert.ok(first.popup.isClosed());
      await pendingPoll(page, first.id);
    }
    const { body } = await nextResponse(page, 'auth.operation.cancel', () => button(page, '取消授权').click());
    assert.ok(body.ok && body.result.cancelled && body.result.operationId === first.id);
    await unsigned(page, first.id, 'cancelled');
  }
  proof.exit = true;
  await button(page, '登录 mobe').or(button(page, '立即加入')).first().waitFor();
  proof.retired = true;
}

async function event(popup, key) {
  await popup.waitForFunction(async name => (await (await fetch('/test/events', { cache: 'no-store' })).json())[name],
    key, { polling: 200, timeout: 20_000 });
}

async function journey(page) {
  const starts = [];
  page.on('request', r => {
    if (new URL(r.url()).pathname === '/daemon/request/auth.login.begin') starts.push(r);
  });
  await button(page, '立即加入').waitFor();
  const first = await begin(page);
  proof.opened = true;
  await retire(page, first);
  if (mode !== 'recover' && !await button(page, '立即加入').isVisible()) {
    const back = button(page, '返回对话');
    if (await back.isVisible()) {
      await back.click();
      await button(page, '立即加入').waitFor();
    }
  }
  const second = await begin(page, true);
  assert.ok(second.id !== first.id && second.code !== first.code && second.url !== first.url);
  assert.notEqual(first.popup, second.popup);
  proof.renewed = true;
  if (mode === 'recover') {
    await decide(first.popup, true);
    await event(second.popup, 'pendingAfterLate');
    await pendingPoll(page, second.id);
    assert.equal(loginState(await status(), first.id), 'cancelled');
    assert.equal(await link(page).getAttribute('href'), second.url);
    proof.staleIgnored = true;
  }
  await decide(second.popup, true);
  if (mode === 'recover') {
    await event(second.popup, 'interrupted');
    await pendingPoll(page, second.id);
    proof.offlinePending = true;
    assert.ok(await second.popup.evaluate(async () => (await fetch('/test/restore', { method: 'POST' })).ok));
  }
  try {
    await assistant(page).waitFor({ timeout: 70_000 });
  } catch (error) {
    if (error.name !== 'TimeoutError') throw error;
    const current = await status();
    proof.landingTimeout = true;
    proof.authenticated = current.authenticated === true;
    proof.expectedOwner = current.owner === username;
    proof.expectedUsername = current.username === username;
    proof.deviceReady = current.deviceReady === true;
    proof.initialized = current.initialized === true;
    proof.chatPage = await page.locator('.app-frame[data-shell-page="chat"]').isVisible();
    proof.assistantCard = await page.locator('[data-mobe-card="true"]').first().isVisible();
    proof.loginReturn = await button(page, '登录 mobe').isVisible();
    return;
  }
  await page.locator('.chat-view__subject-name').waitFor();
  await page.locator('[data-chat-status="empty"], [data-chat-status="ready"]').waitFor();
  proof.assistant = true;
  const final = await status();
  assert.equal(starts.length, 2);
  assert.ok(final.authenticated && final.deviceReady && final.initialized);
  assert.equal(final.username, username);
  assert.equal(final.owner, username);
  proof.identity = true;
}

async function run() {
  assert.equal(resolve(process.env.MOBE_BIN), resolve(MOBE));
  assert.match(issuer, /^https:\/\/127\.0\.0\.1:\d+$/);
  await prepareRoot(root);
  const deadline = Date.now() + 245_000;
  const env = cleanEnvironment(root);
  delete env.MOBE_USER_ID;
  Object.assign(env, {
    SSL_CERT_FILE: ca, MOBE_GUI_BACKEND_DRIVER: 'daemon', MOBE_SERVICE_AUTOINSTALL: '0',
    MOBE_DAEMON_AUTOSTART: '0', MOBE_DAEMON_IDLE_SECONDS: '900',
  });
  const daemon = launch(MOBE, ['daemon', 'run', '--json'], { env, stdio: 'ignore' });
  let host;
  let browser;
  try {
    await waitFor(async () => {
      assert.equal(daemon.exitCode, null);
      return (await read('ping').catch(() => null))?.phase === 'bootstrap';
    }, 'isolated daemon', 45_000);
    host = launch(MOBE, ['gui', '--no-open', '--json', '--port', '0'], { env, stdio: ['ignore', 'pipe', 'pipe'] });
    const { payload, line } = await waitForStartup(host, captureProcess(host));
    assert.equal(payload.backend_driver, 'daemon');
    assert.equal(payload.mode, 'normal');
    assert.equal(payload.live_source, false);
    assert.ok((await realpath(payload.handoff_path)).startsWith(await realpath(root) + sep));
    await assertPrivateHandoffPath(root, payload.handoff_path);
    const url = (await readFile(payload.handoff_path, 'utf8')).trim();
    assertPrivateHandoff(payload, line, payload.handoff_path, url);
    const launchUrl = new URL(url);
    assert.equal(launchUrl.protocol, 'http:');
    assert.equal(launchUrl.hostname, '127.0.0.1');
    assert.ok(launchUrl.port && !launchUrl.username && !launchUrl.password);
    const local = launchUrl.origin;
    browser = await launchBrowser();
    const page = await browser.newPage({
      viewport: { width: 1440, height: 900 }, ignoreHTTPSErrors: true, serviceWorkers: 'block',
    });
    page.context().setDefaultTimeout(18_000);
    await page.context().route(address => ![local, issuer].includes(address.origin), route => route.abort());
    await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 45_000 });
    proof.ready = true;
    await Promise.race([
      journey(page),
      new Promise((_, reject) => {
        setTimeout(() => reject(new Error('login journey timeout')), Math.max(0, deadline - Date.now())).unref();
      }),
    ]);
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

try {
  await run();
} catch {
  if (!proof.ready || proof.identity) process.exitCode = 1;
}
process.stdout.write(JSON.stringify(proof));
