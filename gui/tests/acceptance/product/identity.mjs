/**
 * #3176. The parent performs device approval. Credentials stay in Python.
 * Invitations and the retry challenge travel only through private pipes.
 */
import assert from 'node:assert/strict';
import { contactProfileText } from './contacts/evidence.mjs';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { launchBrowser, openContacts } from '../support/browser.mjs';
import {
  assertPrivateHandoff, assertPrivateHandoffPath, captureProcess, launch, stopChild, waitForStartup,
} from '../support/cli.mjs';
import { cleanEnvironment, CONNECTED_READY, MOBE } from '../support/home.mjs';
import { freePort } from '../support/ipc-proxy.mjs';
import { nextResponse, openOrgDialog, sidebarPill } from '../org/org-page.mjs';

const stream = createInterface({ input: process.stdin });
const lines = stream[Symbol.asyncIterator]();
const config = JSON.parse((await lines.next()).value);
async function checkpoint(name) {
  process.stdout.write(JSON.stringify({ checkpoint: name }) + '\n');
  return JSON.parse((await lines.next()).value);
}
async function visible(locator, timeout = 5000) {
  try {
    await locator.waitFor({ timeout });
    return true;
  } catch (error) {
    if (error.name !== 'TimeoutError') throw error;
    return false;
  }
}
const button = (scope, name) => scope.getByRole('button', { name, exact: true });

async function login(page, data) {
  const { invitation } = data;
  const observer = invitation ? observeInvitations(page, invitation) : null;
  async function begin() {
    if (invitation) {
      if (await button(page, '立即加入').isVisible()) await button(page, '立即加入').click();
      await page.getByLabel('邀请码或邀请链接').fill(invitation);
    } else if (await button(page, '立即加入').isVisible()) {
      await button(page, '立即加入').click();
      await button(page, '去登录').click();
    }
    const previousPages = new Set(page.context().pages());
    const navigation = page.context().waitForEvent('response', {
      predicate: r => r.request().isNavigationRequest() && new URL(r.url()).origin === data.issuer,
      timeout: 15_000,
    }).catch(error => {
      if (error.name !== 'TimeoutError') throw error;
      return null;
    });
    const [response] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname.endsWith('/auth.login.begin')),
      button(page, invitation ? '登录后加入组织' : '登录 mobe').click(),
    ]);
    const result = await response.json();
    assert.ok(result.ok);
    const { operationId, verification } = result.result;
    const link = page.getByRole('link', { name: '打开授权页', exact: true });
    const opened = await navigation;
    if (!opened?.ok() || opened.url() !== verification.verificationUri ||
        await link.getAttribute('href') !== opened.url()) return null;
    const popup = opened.frame().page();
    await popup.waitForLoadState('domcontentloaded');
    const receipt = await opened.json();
    if (previousPages.has(popup) || popup.url() !== opened.url() || receipt.status !== 'pending'
        || !receipt.user_code || receipt.user_code !== verification.userCode
        || !(await popup.locator('body').innerText()).includes(receipt.user_code)) return null;
    await popup.close();
    return { code: receipt.user_code, url: opened.url(), operationId };
  }
  await button(page, '立即加入').waitFor();
  const hero = page.locator('.first-use-page');
  const tagline = hero.getByText('让每个人都能调动一支 Agent 团队', { exact: true });
  const welcomeReady = await hero.getByRole('heading', { name: '你好，我是 mobé', exact: true }).isVisible()
    && await tagline.isVisible() && await tagline.evaluate(el => getComputedStyle(el).fontWeight === '400')
    && await hero.getByRole('button').count() === 1 && await button(hero, '立即加入').isVisible();
  const first = await begin();
  if (!first) return { opened: false, codeChanged: false };
  const { body } = await nextResponse(page, 'auth.operation.cancel', () =>
    button(page, invitation ? '取消登录' : '取消授权').click());
  const cancelled = body.ok && body.result.operationId === first.operationId && body.result.cancelled === true
    && await checkpoint({ stage: 'cancelled', old: first.operationId });
  if (!cancelled) return { opened: true, cancelled: false, codeChanged: false };
  const retry = await begin();
  const renewed = Boolean(retry && retry.code !== first.code && retry.url !== first.url);
  const changed = retry && await checkpoint({
    stage: 'retry', old: first.operationId, current: retry.operationId, opened: true, renewed,
  });
  if (!changed) return { opened: true, cancelled: true, codeChanged: false };
  process.stdout.write(JSON.stringify({ userCode: retry.code }) + '\n');
  try {
    const landing = await checkLanding(page, data, observer);
    return { ...landing, welcomeReady, opened: true, cancelled: true, codeChanged: true };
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

function observeInvitations(page, link) {
  const writes = [];
  const replies = [];
  const method = request => new URL(request.url()).pathname.split('/').at(-1);
  const relevant = request => ['org.join', 'org.join.confirm', 'org.join.preview'].includes(method(request));
  page.on('request', request => {
    if (!relevant(request) || method(request) === 'org.join.preview') return;
    writes.push(method(request));
  });
  page.on('response', response => {
    const request = response.request();
    if (!relevant(request)) return;
    replies.push(response.json().then(body => ({
      ok: body.ok === true, org: body.result?.org, code: body.code, method: method(request),
      original: request.postDataJSON().link === link,
      operation: body.result?.operationId ?? request.postDataJSON().operationId,
    })));
  });
  return {
    count: () => writes.length,
    async confirm(dialog, control, expected) {
      const start = replies.length;
      await control.click();
      const done = button(dialog, '完成');
      await done.or(dialog.getByRole('alert').first()).waitFor({ timeout: 85_000 });
      const all = await Promise.all(replies);
      const submissions = all.slice(start).filter(item => item.method !== 'org.join.preview');
      const successes = submissions.filter(item => item.ok && item.org === config.org);
      const original = submissions.length > 0 && submissions.every(item =>
        item.method === 'org.join' ? !expected && item.original : Boolean(item.operation)
          && (expected === undefined || item.operation === expected)
          && all.some(preview => preview.method === 'org.join.preview' && preview.ok
            && preview.original && preview.operation === item.operation));
      const joined = await done.isVisible() && (await dialog.innerText()).includes(config.organization);
      if (await done.isVisible()) await done.click();
      return { joined, receipts: successes.length, original };
    },
  };
}

async function checkLanding(page, data, observer) {
  if (data.invitation) {
    const dialog = page.getByRole('dialog', { name: '加入或创建组织' });
    await dialog.waitFor({ timeout: 55_000 });
    const join = button(dialog, '加入组织').or(button(dialog, '确认加入'));
    await join.waitFor();
    const description = await dialog.innerText();
    const clean = observer.count() === 0 && await checkpoint('beforeConfirmation');
    return {
      resumed: true, identity: description.includes(data.username),
      organization: description.includes(config.organization), clean, codeChanged: true,
      ...clean && await observer.confirm(dialog, join),
    };
  }
  const chat = page.locator('.app-frame[data-shell-page="chat"]');
  const active = chat.locator('[data-mobe-card="true"][aria-current="true"]');
  await active.waitFor({ timeout: 65_000 });
  await chat.locator('.chat-view__subject-name').waitFor();
  const signedIn = !await page.getByRole('heading', { name: '本机模型账号' }).isVisible();
  const ids = [];
  page.on('request', r => {
    if (new URL(r.url()).pathname.endsWith('/conversations.history')) ids.push(r.postDataJSON().conversationId);
  });
  await chat.locator('[data-chat-status="empty"],[data-chat-status="ready"]').waitFor();
  const firstName = await chat.locator('.chat-view__subject-name').innerText();
  await checkpoint('fresh');
  await openContacts(page);
  await page.locator('[data-mobe-card="true"]').click();
  await active.waitFor();
  const sameFreshTarget = firstName.length > 0 && firstName === await chat.locator('.chat-view__subject-name').innerText()
    && await checkpoint('freshReopened');
  const seeded = await checkpoint('seed');
  const marker = chat.getByText(seeded.marker, { exact: true }).first();
  ids.length = 0;
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.locator('[data-mobe-card="true"]').click();
  await active.waitFor();
  const existing = await visible(marker, 20_000) && ids.includes(seeded.key);
  await checkpoint('initial');
  await openContacts(page);
  ids.length = 0;
  await page.locator('[data-mobe-card="true"]').click();
  await active.waitFor();
  const reopened = await visible(marker, 20_000) && ids.includes(seeded.key);
  const uniqueAgent = await checkpoint('reopened');
  return { signedIn, codeChanged: true, uniqueAgent, sameAgent: Boolean(sameFreshTarget && existing && reopened) };
}

async function invite(page) {
  const observer = observeInvitations(page, config.link);
  const hints = [];
  page.on('console', entry => hints.push(entry.text()));
  async function paste(value) {
    const dialog = await openOrgDialog(page);
    await dialog.getByRole('tab', { name: '用邀请链接加入' }).click();
    await dialog.getByLabel('邀请码或邀请链接').fill(value);
    return dialog;
  }
  const dialog = await paste(config.expired);
  const [refusal] = await Promise.all([
    page.waitForResponse(r => /\/org\.join(?:\.preview)?$/.test(new URL(r.url()).pathname)),
    button(dialog, '加入组织').or(button(dialog, '核对邀请')).or(button(dialog, '核对组织')).click(),
  ]);
  const status = await refusal.json();
  const expired = await visible(dialog.getByText(/已过期/).first());
  const redacted = ![...hints, await dialog.innerText(), JSON.stringify(status)]
    .some(s => s.includes(config.expired) || s.includes(config.expired.slice(-40)));
  const refusedWrites = new URL(refusal.url()).pathname.endsWith('/org.join') ? 1 : 0;
  const noAdmission = await checkpoint({ step: 'expired', writes: observer.count() - refusedWrites });
  const before = observer.count();
  async function review(box) {
    const check = button(box, '核对组织').or(button(box, '核对邀请'));
    const join = button(box, '加入组织');
    await join.or(check).waitFor();
    const checked = await check.isVisible();
    const confirm = checked ? button(box, '确认加入') : join;
    let operation = null;
    if (checked) {
      const [request] = await Promise.all([
        page.waitForRequest(r => new URL(r.url()).pathname.endsWith('/org.join.preview'), { timeout: 20_000 })
          .catch(error => { if (error.name !== 'TimeoutError') throw error; }),
        check.click(),
      ]);
      const response = await request?.response();
      if (response?.ok() && request.postDataJSON().link === config.link) {
        const { ok, result } = await response.json();
        if (ok && result.name === config.organization && 'group-' + result.spaceId === config.org
            && Number.isSafeInteger(result.expiresAtMs) && result.expiresAtMs > Date.now()
            && typeof result.operationId === 'string' && result.operationId.trim()) operation = result.operationId;
      }
    }
    const enabled = await visible(confirm) && await confirm.isEnabled();
    const summary = await box.innerText();
    const identity = [config.organization, config.inviter, config.username].every(s => summary.includes(s));
    return { operation, identity, confirm, enabled, rechecked: Boolean(operation && identity && enabled) };
  }
  await dialog.getByLabel('邀请码或邀请链接').fill(config.link);
  const check = await review(dialog);
  const beforeClose = await checkpoint({ step: 'beforeClose', writes: observer.count() - before });
  const result = {
    refused: status.ok === false && refusal.request().postDataJSON().link === config.expired,
    expired, redacted, noAdmission, beforeClose, preview: Boolean(check.operation),
    cancelled: false, rechecked: check.rechecked, checked: false, clean: false,
  };
  if (!noAdmission || !beforeClose) return result;
  await button(dialog, '取消').click();
  await dialog.waitFor({ state: 'hidden' });
  result.cancelled = await checkpoint({ step: 'cancelled', writes: observer.count() - before });
  if (!result.cancelled) return result;
  const retry = await paste(config.link);
  const next = await review(retry);
  const clean = await checkpoint({ step: 'beforeConfirmation', writes: observer.count() - before });
  return {
    ...result, clean, checked: next.rechecked && check.rechecked, identity: next.identity && check.identity,
    ...clean && next.enabled && await observer.confirm(retry, next.confirm, next.operation),
  };
}

async function verifyPerson(page, person) {
  if (await person.count() !== 1 || !(await person.isEnabled())) return false;
  await person.click();
  const chat = page.locator('.app-frame[data-shell-page="chat"]');
  const editor = chat.getByRole('textbox', { name: '发消息', exact: true });
  if (!await visible(editor, 12_000)) return false;
  const message = 'W53 membership request';
  await editor.fill(message);
  const [response] = await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname.endsWith('/message.send')),
    button(chat, '发送').click(),
  ]);
  const sent = response.request().postDataJSON();
  const body = await response.json();
  return sent.to.length === 1 && sent.to[0] === config.target && sent.message === message && body.ok
    && body.result.deliveries.some(row => row.target === config.target && row.accepted);
}

async function contactOwner(page) {
  await openContacts(page);
  const owner = page.locator('[data-contacts-group="members"]').getByRole('listitem')
    .filter({ hasText: config.username });
  const person = owner.getByRole('button', { name: /发消息/ });
  return { correctChat: await visible(person, 15_000) && await verifyPerson(page, person) };
}

async function addMember(page) {
  const chat = page.locator('section[data-chat-kind="group"]');
  const panel = page.locator('aside.ui-object-panel');
  await page.locator('[data-conversation-id="' + config.group + '"]').getByRole('button').first().click();
  await button(chat, '打开对象面板').click();
  await button(panel, '管理成员').click();
  await button(panel, '＋ 添加成员').click();
  await panel.getByRole('searchbox').fill(config.username);
  await panel.getByRole('checkbox', { name: config.username, exact: true }).check();
  await button(panel, '下一步').click();
  const dialog = page.getByRole('dialog');
  await dialog.getByText('@' + config.username, { exact: true }).waitFor();
  await button(dialog, '确认添加').click();
  return { added: await visible(panel.getByText('3 位成员', { exact: true }), 20_000) };
}

async function contacts(page) {
  await openContacts(page);
  const directory = page.locator('[data-page="contacts"]');
  const members = directory.locator('[data-contacts-group="members"]');
  const agents = directory.locator('[data-contacts-group="agents"]');
  const rows = members.getByRole('listitem');
  const code = agents.getByRole('listitem').filter({ has: page.getByText('Code', { exact: true }) });
  await members.getByRole('heading', { name: '成员 · ' + config.organization }).waitFor();
  await rows.nth(1).waitFor();
  await code.waitFor();
  const search = directory.locator('input[type="search"], input[placeholder*="搜索"]').first();
  const filterAgent = directory.getByText('只看 Agent', { exact: true });
  const filterMember = directory.getByText('只看成员', { exact: true });
  const all = directory.getByText('全部', { exact: true }).first();
  const available = await search.isVisible();
  const filters = await filterAgent.isVisible() && await filterMember.isVisible() && await all.isVisible();
  const twins = rows.filter({ has: page.getByText(config.common, { exact: true }) });
  const pair = await twins.count() === 2;
  const result = {
    searched: false, distinct: false, profile: false, returned: false, empty: null,
    filtered: false, reset: null, agentChat: false, correctChat: false,
  };
  const accountToken = name => new RegExp('(?<![\\w.-])' + name + '(?![\\w.-])');
  const account = rows.filter({ hasText: accountToken(config.username) });
  const other = rows.filter({ hasText: accountToken(config.other) });
  const details = page.locator('aside.ui-object-panel');
  const memberText = () => contactProfileText(details, config.common, accountToken(config.username), accountToken(config.other), visible);
  if (available) {
    await search.fill('not-a-real-contact-3176');
    result.empty = await visible(directory.getByText(/没有匹配|无结果|未找到/).first())
      && await rows.count() === 0 && await agents.getByRole('listitem').count() === 0;
    await search.clear();
    if (filters) await filterMember.click();
    await search.fill(config.common);
    result.distinct = pair && await visible(twins.nth(1)) && await account.count() === 1 && await other.count() === 1
      && !await account.and(other).count();
    await search.fill('@' + config.username);
    result.searched = result.distinct && await visible(account) && await rows.count() === 1;
    if (result.searched) {
      await account.getByText(config.common, { exact: true }).click();
      if (await visible(details)) {
        const profile = await memberText();
        result.profile = [config.common, config.username, config.organization].every(s => profile.includes(s))
          && !profile.includes(config.other);
        await button(details, '关闭面板').click();
        await details.waitFor({ state: 'hidden' });
        result.returned = filters && await search.inputValue() === '@' + config.username
          && await account.isVisible() && await rows.count() === 1
          && await filterMember.evaluate(el => Boolean(el.closest('[aria-pressed="true"],[aria-selected="true"],[aria-checked="true"]')));
      }
    }
    await search.clear();
  }
  result.unchanged = await checkpoint('profiles');
  if (available && filters) {
    await all.click();
    const both = await visible(twins.nth(1)) && await visible(code);
    await filterAgent.click();
    const onlyAgents = await search.inputValue() === '' && await code.isVisible() && !await rows.count();
    await search.fill('Code');
    const foundAgent = await code.isVisible() && await agents.getByRole('listitem').count() === 1;
    await search.clear();
    await filterMember.click();
    const onlyMembers = await search.inputValue() === '' && await twins.count() === 2
      && !await agents.getByRole('listitem').count();
    await search.fill(config.common);
    result.filtered = both && onlyAgents && foundAgent && onlyMembers && await twins.count() === 2;
    await search.clear();
    await all.click();
    result.reset = await search.inputValue() === '' && await visible(twins.nth(1)) && await visible(code);
  }
  const member = twins.and(account);
  result.memberAccount = await member.count() === 1 && await account.count() === 1
    && await member.isVisible() && !await member.and(other).count();
  result.memberProfile = false;
  if (result.memberAccount) {
    await member.getByText(config.common, { exact: true }).click();
    if (await visible(details)) {
      const profile = await memberText();
      result.memberProfile = profile.includes(config.common) && accountToken(config.username).test(profile)
        && !accountToken(config.other).test(profile) && profile.includes(config.organization);
      await button(details, '关闭面板').click();
      await details.waitFor({ state: 'hidden' });
    }
  }
  const chatAgent = code.getByRole('button', { name: /发消息/ });
  const owned = new RegExp('(?:所属账号|提供者|所有者)\\s*[·:：]?\\s*(?:user:|@)?' + config.other + '(?![\\w.-])');
  result.ownerRow = owned.test(await code.innerText());
  await code.getByText('Code', { exact: true }).click();
  const agentDialog = page.getByRole('dialog', { name: 'Code', exact: true });
  const agentProfile = details.or(agentDialog);
  result.ownerProfile = false;
  if (await visible(agentProfile)) {
    const profile = await contactProfileText(agentProfile, 'Code', owned, accountToken(config.username), visible);
    result.ownerProfile = /\bCode\b/.test(profile) && owned.test(profile)
      && !accountToken(config.username).test(profile);
    if (await details.isVisible()) await button(details, '关闭面板').click();
    else await page.keyboard.press('Escape');
    await agentProfile.waitFor({ state: 'hidden' });
  }
  result.provider = result.ownerRow && result.ownerProfile;
  result.profilesReadOnly = await checkpoint('profiles');
  if (result.memberAccount && result.memberProfile) {
    result.correctChat = await verifyPerson(page, member.getByRole('button', { name: /发消息/ }));
  }
  if (!await directory.isVisible()) await openContacts(page);
  const enabled = chatAgent.and(page.locator('button:enabled'));
  if (await visible(enabled) && await code.count() === 1 && owned.test(await code.innerText())
      && await chatAgent.count() === 1 && await chatAgent.isVisible() && await chatAgent.isEnabled()) {
    const ids = [];
    page.on('request', r => {
      if (new URL(r.url()).pathname.endsWith('/conversations.history')) ids.push(r.postDataJSON().conversationId);
    });
    await chatAgent.click();
    result.marker = await visible(page.locator('[data-page="chat"]').getByText(config.code.marker, { exact: true }).first(), 12_000);
    result.agentChat = result.marker && ids.includes(config.code.key);
  }
  return { ...result, pair };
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
  const recents = page.getByRole('navigation', { name: '最近对话' });
  const recent = recents.locator('[data-conversation-id="' + config.priorGroup + '"]');
  const dm = recents.locator('[data-conversation-id="' + config.priorPerson?.key + '"]');
  const workPage = page.locator('.app-frame[data-shell-page="chat"]');
  const composer = workPage.locator('section[data-chat-kind="group"]').getByRole('textbox', { name: '发消息', exact: true });
  const showDraft = async () => {
    await sidebarPill(page).click();
    const menu = page.getByRole('group', { name: '切换组织' });
    const previous = menu.locator('[data-org="' + config.priorOrg + '"]').getByRole('button').first();
    if (await previous.getAttribute('aria-current') === 'true') await page.keyboard.press('Escape');
    else await previous.click();
    await menu.waitFor({ state: 'hidden' });
    await recent.getByRole('button').first().click();
    await composer.waitFor();
  };
  const showPerson = async () => {
    if (!await visible(dm, 15_000)) return false;
    await dm.getByRole('button').first().click();
    return visible(workPage.locator('[data-page="chat"]').getByText(config.priorPerson.marker, { exact: true }).first());
  };
  if (!config.closed) {
    await showDraft();
    assert.ok(await showPerson());
    await recent.getByRole('button').first().click();
    await composer.fill(draft);
    assert.equal(await composer.inputValue(), draft);
    assert.ok(await workPage.isVisible() && await dm.isVisible() && await recent.isVisible());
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
    const newPill = await visible(sidebarPill(page).getByText(config.organization, { exact: true }));
    const work = await workPage.isVisible();
    const redirected = await page.locator('.app-frame[data-shell-page="org"]').isVisible();
    if (!work) await page.locator('[data-mobe-card="true"]').click();
    const ready = await visible(page.locator('[data-recents="ready"], [data-recents="empty"]'))
      && !await page.locator('.recents__error').count();
    const hiddenGroup = ready && !await recent.count();
    const hiddenPerson = ready && !await dm.count()
      && !await recents.locator('[data-object-id="' + config.priorPerson.peer + '"]').count();
    const menu = page.getByRole('group', { name: '切换组织' });
    await sidebarPill(page).click();
    const selected = menu.locator('[data-org="' + config.org + '"] [aria-current="true"]');
    const switched = newPill && await visible(selected) && (await selected.innerText()).includes(config.organization);
    await page.keyboard.press('Escape');
    await menu.waitFor({ state: 'hidden' });
    await showDraft();
    const preserved = await composer.inputValue() === draft;
    const restoredPerson = await showPerson();
    return { joined: true, newPill, work, redirected, switched, ready, hiddenGroup, hiddenPerson, preserved, restoredPerson };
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
    const issuer = config.login?.issuer;
    if (issuer) assert.match(issuer, /^https:\/\/127\.0\.0\.1:\d+$/);
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, ignoreHTTPSErrors: Boolean(issuer) });
    page.setDefaultTimeout(30_000);
    const origin = new URL(url).origin;
    await page.context().route(u => u.origin !== origin, route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin === issuer && url.pathname === '/device' && request.method() === 'GET'
          && request.isNavigationRequest()) return route.continue();
      return route.abort();
    });
    await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 60_000 });
    await page.locator(CONNECTED_READY).waitFor({ timeout: 60_000 });
    if (config.phase === 'login') return await login(page, config.login);
    if (config.phase === 'invite') return await invite(page);
    if (config.phase === 'publish') return await publishInvitation(page);
    if (config.phase === 'address') return await publishAddress(page);
    if (config.phase === 'request') return await requestAddress(page);
    if (config.phase === 'contactOwner') return await contactOwner(page);
    if (config.phase === 'add') return await addMember(page);
    if (config.phase === 'contacts') return await contacts(page);
    throw new Error('Unexpected phase');
  } finally {
    await browser?.close();
    await stopChild(host);
  }
}

try {
  process.stdout.write(JSON.stringify({ result: await main() }) + '\n');
} finally {
  stream.close();
  process.stdin.unref();
}
