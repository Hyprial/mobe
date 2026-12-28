/**
 * #3176. The parent performs device approval. Credentials stay in Python.
 * Invitations and the retry challenge travel only through private pipes.
 */
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { text } from 'node:stream/consumers';
import { launchBrowser, openContacts } from '../support/browser.mjs';
import {
  assertPrivateHandoff, assertPrivateHandoffPath, captureProcess, launch, stopChild, waitForStartup,
} from '../support/cli.mjs';
import { cleanEnvironment, CONNECTED_READY, MOBE } from '../support/home.mjs';
import { freePort } from '../support/ipc-proxy.mjs';
import { nextResponse, openOrgDialog, sidebarPill } from '../org/org-page.mjs';

const config = JSON.parse(await text(process.stdin));
const button = (scope, name) => scope.getByRole('button', { name, exact: true });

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
  process.stdout.write(JSON.stringify({ userCode: code }) + '\n');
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

async function openManagement(page) {
  await sidebarPill(page).click();
  const entry = page.getByRole('group', { name: '切换组织' }).locator('[data-org="' + config.org + '"]');
  await button(entry, '管理 ' + config.organization).click();
  await page.locator('[data-org-section="basics"]').waitFor();
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write'], { origin: new URL(page.url()).origin });
}

async function publishInvitation(page) {
  await openManagement(page);
  await page.getByRole('tab', { name: '成员名册', exact: true }).click();
  const issued = [];
  page.on('request', request => {
    if (new URL(request.url()).pathname.endsWith('/org.invite')) {
      const params = request.postDataJSON();
      issued.push(params.org === config.org && params.verifyAccount === true);
    }
  });
  const invite = button(page.locator('[data-org-section="roster"]'), '邀请成员');
  const dialog = page.getByRole('dialog', { name: '邀请成员加入 ' + config.organization });
  await invite.click();
  await button(dialog, '取消').click();
  await dialog.waitFor({ state: 'hidden' });
  const cancelled = issued.length === 0;
  await invite.click();
  const { body } = await nextResponse(page, 'org.invite', () => button(dialog, '生成邀请链接').click());
  assert.ok(body.ok);
  const receipt = page.getByRole('dialog', { name: '邀请链接已生成' });
  const link = await receipt.locator('code').first().textContent();
  await button(receipt, '复制链接').click();
  await receipt.getByRole('status').filter({ hasText: '已复制' }).waitFor();
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  const matches = issued.length === 1 && issued[0] && link === body.result.link && copied === link &&
    copied.startsWith('mobe://join#v4.') && !(await receipt.innerText()).includes('已发送');
  return { matches, cancelled, link: matches ? copied : null };
}

async function publishAddress(page) {
  await openManagement(page);
  const toggle = page.getByRole('switch', { name: '接受申请' });
  await toggle.waitFor();
  const set = async desired => {
    if (await toggle.isChecked() !== desired) {
      const { body } = await nextResponse(page, 'org.request_policy.set', () => toggle.click());
      assert.ok(body.ok);
      assert.equal(body.result.accept, desired);
      await page.locator('[data-org-request-policy-state]').filter({ hasText: desired ? '已开启' : '已关闭' }).waitFor({ timeout: 5000 });
    }
  };
  if (config.closeAfter) await set(false);
  await set(true);
  const { body } = await nextResponse(page, 'org.address', () => button(page, '显示组织地址').click());
  assert.ok(body.ok);
  assert.equal(body.result.org, config.org);
  const display = page.locator('[data-org-address-text]');
  await display.waitFor();
  await button(page, '复制组织地址').click();
  await page.getByRole('status').filter({ hasText: '已复制' }).first().waitFor();
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  const matches = copied === body.result.address && copied === await display.textContent() && copied.startsWith('mobe-org:v2:');
  if (config.closeAfter) await set(false);
  return { matches, address: matches ? copied : null };
}

async function requestAddress(page) {
  const sent = [];
  const draft = 'unsent address application';
  const recent = page.getByRole('navigation', { name: '最近对话' }).locator('[data-conversation-id="' + config.priorGroup + '"]').getByRole('button').first();
  const composer = page.locator('section[data-chat-kind="group"]').getByRole('textbox', { name: '发消息', exact: true });
  const showDraft = async () => {
    await sidebarPill(page).click();
    const menu = page.getByRole('group', { name: '切换组织' });
    const previous = menu.locator('[data-org="' + config.priorOrg + '"]').getByRole('button').first();
    if (await previous.getAttribute('aria-current') === 'true') await page.keyboard.press('Escape');
    else await previous.click();
    await menu.waitFor({ state: 'hidden' });
    await recent.click();
    await composer.waitFor();
  };
  if (!config.closed) {
    await showDraft();
    await composer.fill(draft);
    assert.equal(await composer.inputValue(), draft);
  }
  page.on('request', req => {
    if (new URL(req.url()).pathname.endsWith('/org.request')) sent.push(req.postDataJSON().address === config.address);
  });
  const open = async () => {
    const dialog = await openOrgDialog(page);
    await dialog.getByRole('tab', { name: '申请加入' }).click();
    return [dialog, dialog.getByLabel('组织地址', { exact: true })];
  };
  let [dialog, field] = await open();
  let invalid = null;
  let cancelled = null;
  if (config.closed) {
    await field.fill('mobe-org:v2:broken');
    await button(dialog, '申请加入').click();
    await dialog.getByText('请粘贴有效的 mobe-org:v2: 组织地址', { exact: true }).waitFor();
    invalid = await field.getAttribute('aria-invalid') === 'true' && sent.length === 0;
    await field.fill(config.address);
    await button(dialog, '关闭').click();
    await dialog.waitFor({ state: 'hidden' });
    cancelled = sent.length === 0;
    [dialog, field] = await open();
  }
  await field.fill(config.address);
  for (let attempt = 0; attempt < 8; attempt++) {
    const control = button(dialog, attempt ? '再次查询' : '申请加入');
    const [response] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname.endsWith('/org.request'), { timeout: 65000 }),
      control.click(),
    ]);
    const result = await response.json();
    assert.equal(sent.length, attempt + 1);
    assert.ok(sent.every(Boolean));
    if (result.code === 'REQUEST_PENDING') continue;
    if (config.closed) {
      return { invalid, cancelled, refused: !result.ok && result.code === 'ORG_REQUESTS_CLOSED' };
    }
    if (!result.ok) return { joined: false };
    await dialog.getByRole('status').filter({ hasText: '已加入 ' + config.organization }).waitFor();
    await button(dialog, '完成').click();
    await dialog.waitFor({ state: 'hidden' });
    const stayed = await composer.isVisible() && await composer.inputValue() === draft;
    const redirected = await page.locator('.app-frame[data-shell-page="org"]').isVisible();
    if (!stayed) await showDraft();
    return { joined: true, stayed, redirected, preserved: await composer.inputValue() === draft };
  }
  return {};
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
    if (config.phase === 'publish') return await publishInvitation(page);
    if (config.phase === 'address') return await publishAddress(page);
    if (config.phase === 'request') return await requestAddress(page);
    if (config.phase === 'contacts') return await contacts(page);
    throw new Error('Unexpected phase');
  } finally {
    await browser?.close();
    await stopChild(host);
  }
}

process.stdout.write(JSON.stringify(await main()));
