import assert from 'node:assert/strict';
import { waitFor } from '../support/home.mjs';
import { button } from './support/chat.mjs';
import { fixtureFor } from './support/runtime.mjs';

export const { fixture } = fixtureFor('3179', [
  'user.provider.list', 'user.provider.catalog', 'user.provider.logout', 'user.provider.update',
  'user.provider.tools.inspect', 'user.provider.tools.install',
]);
export const endpoint = method => '**/daemon/request/user.provider.' + method;
export const providerRow = (page, name) => page.locator('.model-provider__head').filter({ hasText: name });
export const keys = async (control, provider) =>
  ((await control('access')).find(row => row.provider === provider)?.keys ?? []).map(key => key.keyId).sort();

export async function device(page) {
  await page.locator('.app-sidebar').getByRole('button', { name: /^设备(?:：|$)/ }).click();
  const current = page.getByRole('list', { name: '设备列表' }).getByRole('listitem')
    .filter({ has: page.getByText('当前', { exact: true }) });
  await current.getByRole('button', { name: / 的设置$/ }).click();
  await button(page, '第三方依赖').waitFor();
}

export async function accounts(page, { failure = false } = {}) {
  const add = button(page, '添加供应商');
  if (await add.isVisible()) return;
  if (!await button(page, '第三方依赖').isVisible()) await device(page);
  await page.getByText('本机模型账号', { exact: true }).first().click();
  const consent = page.getByRole('button', { name: /^允许并(读取服务商|查看账号列表)$/ });
  const ready = failure ? button(page, '重新读取').first() : add;
  await waitFor(async () => await consent.isVisible() || await ready.isVisible(), 'provider directory or consent');
  if (await consent.isVisible()) await consent.click();
  await ready.waitFor();
}

export async function add(page, method, provider) {
  await button(page, '添加供应商').click();
  const sheet = page.getByRole('region', { name: '添加供应商' });
  await sheet.getByRole('button', { name: method === 'subscription' ? /用账号登录/ : /输入供应商 ID/ }).first().click();
  const dialog = page.getByRole('dialog').filter({ has: page.locator('input[id$="-provider"]') });
  await dialog.locator('input[id$="-provider"]').fill(provider);
  return dialog;
}

export function verifyRemoved(before, after, target) {
  assert.ok(target && before.includes(target));
  assert.deepEqual(after, before.filter(id => id !== target));
}

export function redacted(secret, ...values) {
  assert.ok(secret && !JSON.stringify(values).includes(secret));
}

export function addedKey(previous, current) {
  assert.equal(current.length, previous.length + 1);
  assert.equal(new Set(current).size, current.length);
  assert.ok(previous.every(id => current.includes(id)));
  const added = current.find(id => !previous.includes(id));
  assert.ok(added);
  return added;
}

export function verifyLogout(params, provider, keyId) {
  assert.ok(keyId && provider);
  assert.equal(params.provider, provider);
  assert.equal(params.keyId, keyId);
  assert.equal(params.accountId, undefined);
}

export function refreshedKeys(calls, since, provider) {
  const call = calls.slice(since).findLast(c => c.method === 'user.provider.list' && c.answer?.ok);
  const row = call?.answer.result.providers.find(entry => entry.provider === provider);
  return row?.keys.map(key => key.keyId);
}
