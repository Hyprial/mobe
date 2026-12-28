/**
 * #3176. Isolated CLI and packaged UI. Authenticated test accounts and
 * one-use invitations are passed on stdin, never in command arguments.
 */
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { request } from 'node:https';
import { resolve } from 'node:path';
import { text } from 'node:stream/consumers';
import { launchBrowser, openContacts } from '../support/browser.mjs';
import {
  assertPrivateHandoff, assertPrivateHandoffPath, captureProcess, launch, stopChild, waitForStartup,
} from '../support/cli.mjs';
import { cleanEnvironment, CONNECTED_READY, MOBE } from '../support/home.mjs';
import { freePort } from '../support/ipc-proxy.mjs';
import { openOrgDialog } from '../org/org-page.mjs';

const config = JSON.parse(await text(process.stdin));
const button = (scope, name) => scope.getByRole('button', { name, exact: true });

async function authorize({ origin, email, password, ca }, code) {
  assert.equal(new URL(origin).hostname, '127.0.0.1');
  const tls = await readFile(ca);
  const post = (path, data, cookie) => new Promise((done, fail) => {
    const headers = { 'Content-Type': 'application/json', Origin: origin };
    if (cookie) headers.Cookie = cookie;
    const req = request(new URL(path, origin), { method: 'POST', headers, ca: tls }, res => {
      res.resume();
      if (res.statusCode !== 200) return fail(new Error('Issuer refused the browser flow'));
      done(res.headers['set-cookie']?.[0]?.split(';')[0]);
    });
    req.on('error', fail);
    req.end(JSON.stringify(data));
  });
  const cookie = await post('/api/auth/sign-in/email', { email, password });
  assert.ok(cookie);
  await post('/api/auth/device/approve', { userCode: code }, cookie);
}

async function login(page, data) {
  const { invitation } = data;
  async function begin() {
    if (invitation) {
      await page.getByLabel('邀请码或邀请链接').fill(invitation);
    } else if (await button(page, '立即加入').isVisible()) {
      await button(page, '立即加入').click();
      await button(page, '去登录').click();
    }
    const [response] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname.endsWith('/auth.login.begin')),
      button(page, invitation ? '登录后加入组织' : '登录 mobe').click(),
    ]);
    const result = await response.json();
    assert.ok(result.ok);
    return result.result.verification.userCode;
  }
  await button(page, '立即加入').waitFor();
  const first = await begin();
  await button(page, invitation ? '取消登录' : '取消授权').click();
  const code = await begin();
  assert.notEqual(code, first);
  await authorize(data, code);
  try {
    return await checkLanding(page, data);
  } catch (error) {
    if (error.name !== 'TimeoutError') throw error;
    return {
      codeChanged: true, landingTimeout: true,
      chatPage: await page.locator('.app-frame[data-shell-page="chat"]').isVisible(),
      assistantCard: await page.locator('[data-mobe-card="true"]').first().isVisible(),
      chatTitle: await page.locator('.chat-view__subject-name').first().isVisible(),
      settingsPage: await page.getByRole('dialog', { name: '用户设置' }).isVisible(),
      welcome: await button(page, '立即加入').isVisible(),
      modelSetup: await page.getByRole('heading', { name: '本机模型账号' }).isVisible(),
    };
  }
}

async function checkLanding(page, data) {
  if (data.invitation) {
    const dialog = page.getByRole('dialog', { name: '加入或创建组织' });
    await dialog.waitFor({ timeout: 55_000 });
    const description = await dialog.innerText();
    return {
      resumed: await button(dialog, '加入组织').isVisible(),
      identity: description.includes(data.username),
      organization: description.includes(config.organization),
      codeChanged: true,
    };
  }
  const chat = page.locator('.app-frame[data-shell-page="chat"]');
  const active = chat.locator('[data-mobe-card="true"][aria-current="true"]');
  await active.waitFor({ timeout: 65_000 });
  await chat.locator('.chat-view__subject-name').waitFor();
  const firstLoad = await chat.locator('.chat-view__subject-name').innerText();
  await openContacts(page);
  await page.locator('[data-mobe-card="true"]').click();
  await active.waitFor();
  const reopened = await chat.locator('.chat-view__subject-name').innerText();
  return {
    signedIn: firstLoad.length > 0 && !await page.getByRole('heading', { name: '本机模型账号' }).isVisible(),
    codeChanged: true, sameAgent: firstLoad === reopened,
    uniqueAgent: await chat.locator('[data-mobe-card="true"]').count() === 1,
  };
}

async function invite(page) {
  const submitted = [];
  const hints = [];
  const dialog = await openOrgDialog(page);
  await dialog.getByRole('tab', { name: '用邀请链接加入' }).click();
  const field = dialog.getByLabel('邀请码或邀请链接');
  page.on('request', r => {
    const method = new URL(r.url()).pathname.split('/').at(-1);
    if (['org.join', 'org.join.confirm'].includes(method)) submitted.push(method);
  });
  page.on('console', entry => hints.push(entry.text()));
  const join = button(dialog, '加入组织');
  await field.fill(config.expired);
  const [refusal] = await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname.endsWith('/org.join')),
    join.click(),
  ]);
  const status = await refusal.json();
  const expired = await dialog.getByText(/已过期/).first().waitFor({ timeout: 8000 })
    .then(() => true, error => {
      if (error.name !== 'TimeoutError') throw error;
      return false;
    });
  const redacted = ![...hints, await dialog.innerText(), JSON.stringify(status)]
    .some(s => s.includes(config.expired) || s.includes(config.expired.slice(-40)));
  const before = submitted.length;
  await field.fill(config.link);
  const check = button(dialog, '核对组织').or(button(dialog, '核对邀请'));
  await join.or(check).waitFor();
  const checked = await check.isVisible();
  if (checked) {
    await check.click();
    await button(dialog, '确认加入').waitFor();
  }
  const summary = await dialog.innerText();
  const valid = await (checked ? button(dialog, '确认加入') : join).isEnabled();
  const named = summary.includes(config.organization) && summary.includes(config.inviter);
  const account = summary.includes(config.username);
  await button(dialog, '取消').click();
  await dialog.waitFor({ state: 'hidden' });
  return {
    checked, refused: status.ok === false, expired, redacted, valid, named, account,
    noWrite: submitted.length === before,
  };
}

async function contacts(page) {
  await openContacts(page);
  const directory = page.locator('[data-page="contacts"]');
  const members = page.locator('[data-contacts-group="members"]');
  const agents = page.locator('[data-contacts-group="agents"]');
  await members.getByRole('heading', { name: '成员 · ' + config.organization }).waitFor();
  await members.getByRole('listitem').nth(1).waitFor();
  await agents.getByText('Code', { exact: true }).waitFor();
  const search = directory.locator('input[type="search"], input[placeholder*="搜索"]').first();
  const filterAgent = directory.getByText('只看 Agent', { exact: true });
  const filterMember = directory.getByText('只看成员', { exact: true });
  const rows = members.getByRole('listitem');
  const account = rows.filter({ hasText: config.username });
  const person = account.getByRole('button', { name: /发消息/ });
  const searched = await search.isVisible();
  let empty = null;
  let reset = null;
  if (searched) {
    await search.fill('not-a-real-contact-3176');
    empty = await rows.count() === 0 && await agents.getByRole('listitem').count() === 0;
    await search.fill('');
  }
  const hasFilters = await filterAgent.isVisible() && await filterMember.isVisible();
  let filtered = false;
  if (searched && hasFilters) {
    await filterAgent.click();
    await search.fill('Code');
    filtered = await agents.getByText('Code', { exact: true }).isVisible() && !await account.isVisible();
    await search.clear();
    await filterMember.click();
    await search.fill(config.username);
    filtered = filtered && await account.isVisible() && !await agents.getByText('Code', { exact: true }).isVisible();
    await search.clear();
    reset = await account.isVisible();
  }
  let correctChat = false;
  if (await person.count() === 1 && await person.isEnabled()) {
    await person.click();
    const title = page.locator('.app-frame[data-shell-page="chat"] .chat-view__subject-name');
    await title.waitFor();
    correctChat = (await title.innerText()).includes(config.username);
  }
  return { searched, filtered, correctChat, empty, reset };
}

async function main() {
  assert.equal(resolve(MOBE), resolve(process.env.MOBE_BIN));
  const env = cleanEnvironment(config.root);
  delete env.MOBE_USER_ID;
  env.MOBE_DAEMON_AUTOSTART = '0';
  env.MOBE_SERVICE_AUTOINSTALL = '0';
  env.MOBE_GUI_BACKEND_DRIVER = 'daemon';
  const host = launch(MOBE, ['gui', '--stdin-stop', '--no-open', '--json', '--port', String(await freePort())], {
    env, stdio: ['pipe', 'pipe', 'pipe'],
  });
  let browser;
  try {
    const { payload, line } = await waitForStartup(host, captureProcess(host));
    assert.equal(payload.mode, 'normal');
    assert.equal(payload.backend_driver, 'daemon');
    assert.equal(payload.live_source, false);
    await assertPrivateHandoffPath(config.root, payload.handoff_path);
    const url = (await readFile(payload.handoff_path, 'utf8')).trim();
    assertPrivateHandoff(payload, line, payload.handoff_path, url);
    browser = await launchBrowser();
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(30_000);
    const origin = new URL(url).origin;
    await page.context().route(u => u.origin !== origin, route => route.abort());
    await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 60_000 });
    await page.locator(CONNECTED_READY).waitFor({ timeout: 60_000 });
    if (config.phase === 'login') return await login(page, config.login);
    if (config.phase === 'invite') return await invite(page);
    if (config.phase === 'contacts') return await contacts(page);
    throw new Error('Unexpected phase');
  } finally {
    await browser?.close();
    await stopChild(host);
  }
}

process.stdout.write(JSON.stringify(await main()));
