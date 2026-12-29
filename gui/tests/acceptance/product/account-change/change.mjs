/** F04.03. The same installation must refuse another account and still admit the original one. */
import assert from 'node:assert/strict';
import { nextResponse } from '../../org/org-page.mjs';
import { waitFor } from '../../support/home.mjs';
import { button } from '../journey.mjs';
import { field } from '../publication.mjs';
import { bindingConflict } from './checks.mjs';
import { clean, guard, prepare, recover } from './workspace.mjs';

const welcome = page => button(page, '立即加入');
const entry = page => welcome(page).or(button(page, '登录 mobe')).first();
const returnEntry = page => entry(page).or(button(page, '去登录')).first();

async function browserReceipt(page, operationId) {
  const response = await page.waitForResponse(async reply => {
    if (new URL(reply.url()).pathname !== '/daemon/request/auth.operation.get'
      || reply.status() !== 200 || reply.request().postDataJSON()?.operationId !== operationId) return false;
    const body = await reply.json().catch(() => null);
    const state = body?.result?.operation?.state;
    return body?.ok === true && body.result?.ok === true && state && !['pending', 'unknown'].includes(state);
  }, { timeout: 45_000 });
  return (await response.json()).result.operation;
}

async function confirm(popup) {
  await button(popup, '确认登录').click();
  await popup.getByText('approved', { exact: true }).waitFor();
  await popup.close();
}

export async function approve({ page, ipc, issuer, proof }, attempts) {
  const joined = await welcome(page).isVisible();
  if (joined) {
    await welcome(page).click();
    await button(page, '去登录').click();
  } else if (attempts.length === 2 && await button(page, '去登录').isVisible()) {
    await button(page, '去登录').click();
  }
  const [popup, { body, status }] = await Promise.all([
    page.context().waitForEvent('page'),
    nextResponse(page, 'auth.login.begin', () => button(page, '登录 mobe').click()),
  ]);
  assert.equal(status, 200);
  assert.equal(body.ok, true);
  const { operationId: id, verification } = body.result;
  const code = verification.userCode;
  assert.ok(id && code && attempts.every(prior => prior.id !== id && prior.code !== code));
  const url = new URL(verification.verificationUri);
  assert.equal(url.origin, issuer);
  assert.equal(url.pathname, '/device');
  assert.equal(url.searchParams.get('user_code'), code);
  assert.ok(!url.username && !url.password);
  await popup.waitForURL(url.href);
  const link = page.getByRole('link', { name: '打开授权页', exact: true });
  await link.waitFor();
  assert.equal(await link.getAttribute('href'), url.href);
  assert.equal(await popup.locator('#code').innerText(), code);
  const state = await ipc('onboarding.status');
  assert.equal(state.authenticated, false);
  assert.ok(state.operations.some(op => op.kind === 'login' && op.operationId === id && op.state === 'pending'));
  attempts.push({ id, code });
  if (attempts.length !== 2) return confirm(popup);
  proof.welcome = joined;
  proof.secondAttempt = true;
  const [operation] = await Promise.all([
    browserReceipt(page, id),
    confirm(popup).then(() => { proof.approved = true; }),
  ]);
  return { id, operation };
}

export async function ownerReady({ ipc, username }) {
  await waitFor(async () => {
    const state = await ipc('onboarding.status').catch(() => null);
    return state?.authenticated && state.owner === username && state.username === username
      && state.deviceReady && state.initialized;
  }, 'original owner', 70_000);
}

export async function terminal(ipc, operationId, pending) {
  let receipt;
  await waitFor(async () => {
    const result = await ipc('auth.operation.get', { operationId }).catch(() => null);
    receipt = result?.operation;
    return result?.ok && receipt?.state && receipt.state !== pending && receipt.state !== 'unknown';
  }, 'account receipt', 45_000);
  return receipt;
}

async function logout({ page, ipc, proof }) {
  await button(page, '我的账号').click();
  await page.getByRole('menuitem', { name: '退出本机登录', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: '退出本机登录', exact: true });
  const { body, status } = await nextResponse(page, 'auth.logout', () => button(dialog, '退出登录').click());
  assert.equal(status, 200);
  assert.ok(body.ok && body.result.ok && body.result.operationId);
  const { operationId, state } = body.result;
  const receipt = state === 'accepted' ? await terminal(ipc, operationId, 'accepted') : body.result;
  assert.equal(receipt.operationId, operationId);
  if (state === 'accepted') assert.equal(receipt.kind, 'logout');
  assert.ok(receipt.state === 'completed' && receipt.loggedOut && !receipt.failure);
  await waitFor(async () => {
    const current = await ipc('onboarding.status').catch(() => null);
    return current?.authenticated === false;
  }, 'signed out');
  proof.logout = true;
  await entry(page).waitFor();
}

async function secondView(page, preview, name, pages, proof) {
  assert.equal(new URL(page.url()).hash, '');
  const [older] = await Promise.all([
    page.waitForEvent('popup'),
    page.evaluate(() => { window.open(window.location.href, '_blank'); }),
  ]);
  await older.waitForURL(page.url());
  await preview(older, name);
  pages.push(older);
  proof.preview = true;
  await page.bringToFront();
}

async function rejected({ page, ipc, proof, issuer, other }, { id, operation }) {
  proof.observed = true;
  proof.sameOperation = operation.operationId === id && operation.kind === 'login';
  proof.bindingConflict = bindingConflict(operation, id, other, issuer);
  proof.unsigned = (await ipc('onboarding.status')).authenticated === false;
  if (!proof.unsigned) return;
  const message = page.getByText(/已绑定另一个账号/).first();
  await message.waitFor().catch(error => {
    if (error.name !== 'TimeoutError') throw error;
  });
  const text = await page.locator('body').innerText();
  proof.guidance = /已绑定另一个账号/.test(text) && /换一个新的 MOBE_HOME|换用原账号|使用原账号/.test(text);
}

export async function changeAccount(session) {
  const { ipc, page, proof } = session;
  const attempts = [];
  await welcome(page).waitFor();
  await approve(session, attempts);
  await ownerReady(session);
  proof.ownerReady = true;
  await button(page, '我的账号').waitFor({ timeout: 45_000 });
  const original = await prepare(session);
  proof.prepared = true;
  const preview = await guard(page, original.org, proof);
  const pages = [page];
  await secondView(page, preview, original.name, pages, proof).catch(() => { proof.preview = false; });
  await page.bringToFront();
  assert.equal(await field(page).inputValue(), original.draft);
  await logout(session);
  proof.cleanLogout = await clean(pages, original.markers);
  const second = await approve(session, attempts);
  await rejected(session, second);
  proof.cleanConflict = await clean(pages, original.markers);
  if (!proof.unsigned) return;
  await page.reload({ waitUntil: 'domcontentloaded' });
  await returnEntry(page).waitFor();
  proof.cleanReload = await clean(pages, original.markers) && (await ipc('onboarding.status')).authenticated === false;
  await approve(session, attempts);
  await ownerReady(session);
  proof.restored = true;
  await recover(session, pages, original);
}
