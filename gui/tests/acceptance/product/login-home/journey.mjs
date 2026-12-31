/** F02.04. Interrupt only the local UI read after sign-in. Keep both homes network-isolated.
 * The known organization is seeded through daemon IPC before the first interrupted read settles.
 * It cannot stand in for the remote registry, whose discovery is disabled in this environment.
 */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { readFile, realpath } from 'node:fs/promises';
import { join, resolve, sep } from 'node:path';
import { launchBrowser } from '../../support/browser.mjs';
import {
  assertPrivateHandoff, assertPrivateHandoffPath, captureProcess, launch, stopChild, waitForStartup,
} from '../../support/cli.mjs';
import { ipcCall } from '../../support/daemon.mjs';
import { cleanEnvironment, MOBE, prepareRoot, PYTHON, waitFor } from '../../support/home.mjs';
import { nextResponse } from '../../org/org-page.mjs';
import { settings } from '../desktop.mjs';
import { bar, button } from '../journey.mjs';
import { checkAccount, checkNoWrites, checkOrganizations, checkSelection, checkThread, isOrgRead } from './observations.mjs';

let input = '';
for await (const chunk of process.stdin) input += chunk;
const { root, issuer, ca, accounts } = JSON.parse(input);
const proof = { known: {}, fresh: {} };
const card = page => page.locator('.app-frame[data-shell-page="chat"] [data-mobe-card="true"][aria-current="true"]');
const retry = page => button(bar(page), '组织读取失败，重新读取');
const joinOrg = page => button(bar(page), '加入 / 创建组织');
const current = page => button(bar(page), '当前组织，点击切换');
const status = ipc => ipc('onboarding.status');
const operation = (state, id) => state.operations.find(op => op.operationId === id && op.kind === 'login')?.state;

async function observe(entry, flag, run) {
  try {
    await run();
    entry[flag] = true;
    return true;
  } catch (error) {
    if (error instanceof assert.AssertionError || error.name === 'TimeoutError' ||
      error.message.startsWith('timed out waiting for ')) entry[flag] = false;
    return false;
  }
}

async function begin(page, ipc) {
  const welcome = button(page, '立即加入');
  await welcome.or(button(page, '登录 mobe')).first().waitFor();
  if (await welcome.isVisible()) {
    await welcome.click();
    await button(page, '去登录').click();
  }
  const [popup, reply] = await Promise.all([
    page.context().waitForEvent('page'),
    nextResponse(page, 'auth.login.begin', () => button(page, '登录 mobe').click()),
  ]);
  assert.ok(reply.status === 200 && reply.body.ok);
  const { operationId: id, verification } = reply.body.result;
  const url = new URL(verification.verificationUri);
  assert.ok(id && verification.userCode && url.origin === issuer && url.pathname === '/device');
  assert.ok(url.searchParams.get('user_code') === verification.userCode);
  await popup.waitForURL(url.href);
  assert.ok(await popup.locator('#code').innerText() === verification.userCode);
  const account = await status(ipc);
  assert.ok(account.authenticated === false && operation(account, id) === 'pending');
  return { id, code: verification.userCode, popup };
}

async function approve({ popup }) {
  await button(popup, '确认登录').click();
  await popup.getByText('approved', { exact: true }).waitFor();
  await popup.close();
}

async function renew(page, ipc, first) {
  await approve(first);
  await waitFor(async () => operation(await status(ipc), first.id) === 'expired', 'expired device approval');
  assert.equal((await status(ipc)).authenticated, false);
  assert.equal(await card(page).count(), 0);
  const next = await begin(page, ipc);
  assert.ok(next.id !== first.id && next.code !== first.code);
  assert.equal(operation(await status(ipc), first.id), 'expired');
  return next;
}

async function assistant(page, ipc, account, methods) {
  const identity = async () => checkAccount(account, await status(ipc), (await ipc('agent.list')).agents);
  const view = async () => {
    await card(page).waitFor({ timeout: 65_000 });
    await page.locator('[data-chat-status="empty"], [data-chat-status="ready"]').waitFor();
    const title = (await page.locator('.chat-view__subject-name').innerText()).trim();
    assert.ok(title && title === (await card(page).locator('.mobe-card__name').innerText()).trim());
    assert.equal(await page.locator('[data-mobe-card="true"]').count(), 1);
    return identity();
  };
  const threads = async () => {
    const result = await ipc('conversations.list', { from: 'user:' + account, kinds: ['direct'] });
    assert.ok(result.recordAvailable && !result.nextCursor);
    return result.conversations.map(row => row.conversationId);
  };
  const main = await view();
  const before = await threads();
  await settings(page);
  await button(page, '账号与登录').click();
  await page.getByText(account + '（本机账号）', { exact: true }).waitFor();
  await bar(page).locator('[data-mobe-card="true"]').click();
  assert.deepEqual(await view(), main);
  checkThread(before, await threads(), methods);
  const recents = await bar(page).locator('[data-object-id]').evaluateAll(rows => rows.map(row => row.dataset.objectId));
  assert.ok(!recents.some(id => main.includes(id)));
}

async function seedKnown(ipc) {
  const name = '本机组织-' + randomUUID().slice(0, 8);
  const spaceId = randomUUID();
  const created = await ipc('org.create', { name, spaceId });
  assert.ok(created.org === 'group-' + spaceId && created.spaceId === spaceId);
  assert.equal((await ipc('org.use', { org: created.org })).current, created.org);
  return { org: created.org, spaceId, name };
}

async function selection(page, group) {
  let selected = null;
  if (group && group !== 'offline') {
    await current(page).waitFor();
    assert.equal(await current(page).getAttribute('aria-description'), group.name);
    await current(page).click();
    const menu = page.getByRole('group', { name: '切换组织' });
    const row = menu.locator('[data-org]').filter({ has: page.locator('[aria-current="true"]') });
    await row.waitFor();
    selected = await row.getAttribute('data-org');
    await button(row, group.name).waitFor();
    assert.equal(await menu.locator('[data-org]').count(), 1);
    await page.keyboard.press('Escape');
    await menu.waitFor({ state: 'hidden' });
  } else {
    await (group === 'offline' ? retry(page) : joinOrg(page)).waitFor();
    assert.equal(await current(page).count(), 0);
  }
  checkSelection({ retry: await retry(page).isVisible(), join: await joinOrg(page).isVisible(), current: selected }, group);
}

async function visit(page, ipc, seat, account) {
  const entry = proof[seat];
  entry.stage = 'begin';
  const local = new URL(page.url()).origin;
  const endpoint = new URL('/daemon/request/org.list', local).href;
  const methods = [];
  page.on('request', request => {
    if (request.method() === 'POST') methods.push(new URL(request.url()).pathname.split('/').at(-1));
  });
  let login = await begin(page, ipc);
  if (seat === 'fresh' && !await observe(entry, 'renewed', async () => { login = await renew(page, ipc, login); })) return;
  const blocked = new Set();
  const failed = new Set();
  const ready = Promise.withResolvers();
  page.on('requestfailed', request => {
    if (blocked.has(request)) failed.add(request);
  });
  const outage = async route => {
    const request = route.request();
    if (!isOrgRead(local, request.method(), request.url())) return route.continue();
    await ready.promise;
    blocked.add(request);
    await route.abort('connectionfailed');
  };
  await page.route(endpoint, outage);
  let group;
  try {
    entry.stage = 'approval';
    await approve(login);
    await waitFor(async () => {
      const state = await status(ipc).catch(() => null);
      return state?.authenticated && state.deviceReady && state.initialized;
    }, 'signed-in desktop', 70_000);
    const signedIn = await status(ipc);
    if (signedIn.owner !== account || signedIn.username !== account || signedIn.loginExpired) {
      entry.assistant = false;
      return;
    }
    entry.stage = 'fixture';
    entry.signedIn = true;
    group = seat === 'known' ? await seedKnown(ipc) : null;
    checkOrganizations(await ipc('org.list'), group);
  } finally {
    ready.resolve();
  }
  entry.stage = 'localRead';
  await observe(entry, 'outage', async () => {
    await waitFor(() => failed.size > 0, 'interrupted local organization read', 25_000);
    await selection(page, 'offline');
  });
  await observe(entry, 'assistant', () => assistant(page, ipc, account, methods));
  await observe(entry, 'restored', async () => {
    await page.unroute(endpoint, outage);
    const reply = await nextResponse(page, 'org.list', () => retry(page).click());
    assert.ok(reply.status === 200 && reply.body?.ok === true);
    checkOrganizations(reply.body.result, group);
    await selection(page, group);
    checkOrganizations(await ipc('org.list'), group);
    checkAccount(account, await status(ipc), (await ipc('agent.list')).agents);
    assert.equal(methods.filter(method => method === 'auth.login.begin').length, seat === 'known' ? 1 : 2);
    checkNoWrites(methods);
  });
}

async function desktop(context, seat, account) {
  const home = join(root, seat);
  await prepareRoot(home);
  const env = cleanEnvironment(home);
  delete env.MOBE_USER_ID;
  Object.assign(env, {
    SSL_CERT_FILE: ca, MOBE_GUI_BACKEND_DRIVER: 'daemon', MOBE_SERVICE_AUTOINSTALL: '0',
    MOBE_DAEMON_AUTOSTART: '0', MOBE_DAEMON_IDLE_SECONDS: '900',
  });
  assert.equal(env.MOBE_NETWORK_ISOLATED, '1');
  const ipc = (method, params = {}) => ipcCall(join(home, 'state', 'daemon.sock'), method, params);
  const args = ['daemon', 'run', '--json'];
  const daemon = seat === 'known'
    ? launch(PYTHON, ['-m', 'tests.support.org_registry_claim', ...args], { env, stdio: 'ignore' })
    : launch(MOBE, args, { env, stdio: 'ignore' });
  let host;
  let page;
  let restrict;
  try {
    await waitFor(async () => {
      assert.equal(daemon.exitCode, null);
      return (await ipc('ping').catch(() => null))?.phase === 'bootstrap';
    }, 'isolated bootstrap', 45_000);
    host = launch(MOBE, ['gui', '--no-open', '--json', '--port', '0'], { env, stdio: ['ignore', 'pipe', 'pipe'] });
    const { payload, line } = await waitForStartup(host, captureProcess(host));
    assert.ok(payload.mode === 'normal' && payload.backend_driver === 'daemon' && payload.live_source === false);
    assert.ok((await realpath(payload.handoff_path)).startsWith(await realpath(home) + sep));
    await assertPrivateHandoffPath(home, payload.handoff_path);
    const url = (await readFile(payload.handoff_path, 'utf8')).trim();
    assertPrivateHandoff(payload, line, payload.handoff_path, url);
    const local = new URL(url);
    assert.ok(local.protocol === 'http:' && local.hostname === '127.0.0.1' && local.port);
    restrict = address => ![local.origin, issuer].includes(address.origin);
    await context.route(restrict, route => route.abort());
    page = await context.newPage();
    await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 45_000 });
    await Promise.race([
      visit(page, ipc, seat, account),
      new Promise((_, reject) => setTimeout(() => reject(new Error('visit timeout')), 208_000).unref()),
    ]);
  } finally {
    try {
      for (const window of context.pages()) await window.close();
      if (restrict) await context.unroute(restrict);
    } finally {
      try {
        await stopChild(host);
      } finally {
        await stopChild(daemon);
      }
    }
  }
}

async function run() {
  assert.equal(process.env.MOBE_NETWORK_ISOLATED, '1');
  assert.equal(resolve(process.env.MOBE_BIN), resolve(MOBE));
  assert.match(issuer, /^https:\/\/127\.0\.0\.1:\d+$/);
  assert.ok(accounts.length === 2 && accounts[0] !== accounts[1]);
  const browser = await launchBrowser();
  try {
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 }, ignoreHTTPSErrors: true, serviceWorkers: 'block',
    });
    context.setDefaultTimeout(18_000);
    for (const [index, seat] of ['known', 'fresh'].entries()) {
      try {
        await desktop(context, seat, accounts[index]);
      } catch {
        if (seat === 'known' && !proof.known.signedIn) break;
      }
    }
  } finally {
    await browser.close();
  }
}

try {
  await run();
} catch {
  process.exitCode = 1;
}
process.stdout.write(JSON.stringify(proof));
