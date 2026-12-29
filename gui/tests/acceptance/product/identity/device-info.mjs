/** F04.06 compares two separate same-name desktop fixtures. Binding reads and cancellation only.
 * Both phones are synthetic. No transport, phone connection or multi-host revocation is exercised.
 */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { nextResponse } from '../../org/org-page.mjs';
import { cleanEnvironment, pairedUserId, prepareRoot, PYTHON, REPO_ROOT, run, waitFor } from '../../support/home.mjs';
import { settings } from '../desktop.mjs';
import { bar, button, desktop, product } from '../journey.mjs';
import { currentDevice, distinctDesktops, forbidden, localBinding, unchanged } from './device-evidence.mjs';

const owner = 'device-owner-' + randomUUID().slice(0, 8);
const phones = ['甲', '乙'].map(label => '本机测试手机' + label + '-' + randomUUID().slice(0, 8));

async function prepare(root, phone) {
  await prepareRoot(root);
  const env = cleanEnvironment(root);
  env.MOBE_USER_ID = pairedUserId(owner);
  await run(PYTHON, ['-m', 'tests.support.gui_home.paired_phone', root, owner, env.MOBE_USER_ID, phone], {
    cwd: REPO_ROOT, env, timeout: 30_000,
  });
  const marker = await readFile(join(root, 'home', '.test-ready-home'), 'utf8');
  const node = marker.match(/^node_id=(d\.[0-9a-f]{32})$/m)?.[1];
  assert.ok(node && marker.startsWith('test-ready-home\nowner=' + owner + '\n'));
  return { owner, node, phone, name: 'test-ready-device' };
}

async function snapshot(ipc, fixture) {
  const login = await ipc('onboarding.status');
  assert.ok(login.authenticated && login.deviceReady && login.initialized && !login.loginExpired);
  assert.ok(login.owner === fixture.owner && !login.operations.some(row => row.kind === 'logout'));
  const live = await ipc('ping');
  assert.ok(live.nodeId === fixture.node && live.epoch && ['serving', 'reconciled'].includes(live.phase));
  const status = await ipc('mobile.pair.status');
  const binding = status.bindings[0]?.bindingId;
  assert.ok(binding && Number.isSafeInteger(status.generation));
  const before = { ...fixture, epoch: live.epoch, generation: status.generation, binding };
  assert.ok(localBinding(status, before));
  return before;
}

async function matchesIdentifier(surface, field, local) {
  return await field.count() === 1 && await field.isVisible()
    && currentDevice(await field.innerText(), local, await surface.innerText());
}

async function account(page, local, evidence) {
  await settings(page);
  await button(page, '账号与登录').click();
  const account = page.getByRole('region', { name: '账号与登录', exact: true });
  await account.getByText(local.owner + '（本机账号）', { exact: true }).waitFor();
  evidence.owner = true;
  const identifier = account.locator('dt').filter({ hasText: /^本机标识$/ }).locator('..').locator('dd');
  await waitFor(() => matchesIdentifier(account, identifier, local), 'account device identifier', 5000);
  evidence.accountDevice = true;
}

async function devices(page) {
  await button(bar(page), /^设备(?:：|$)/).click();
  const list = page.getByRole('list', { name: '设备列表', exact: true });
  const current = list.getByRole('listitem').filter({ has: page.getByText('当前', { exact: true }) });
  await current.first().waitFor();
  assert.equal(await current.count(), 1);
  return current;
}

async function inspectPhones(page, local, other) {
  const { status, body } = await nextResponse(page, 'mobile.pair.status', () => button(page, '连接手机').click());
  assert.ok(status === 200 && body?.ok && localBinding(body.result, local));
  const dialog = page.getByRole('dialog', { name: '连接手机', exact: true });
  const paired = dialog.getByRole('region', { name: '已配对的手机' });
  const rows = paired.getByRole('listitem');
  await rows.first().waitFor();
  assert.equal(await rows.count(), 1);
  await rows.getByText(local.phone, { exact: true }).waitFor();
  const text = await dialog.innerText();
  assert.ok(!text.includes(other) && !text.includes(local.binding) && !text.includes('nodekey:'));
  return { dialog, rows };
}

async function cancel(page, local, other, rows) {
  await button(rows, '撤销').click();
  const prompt = page.getByRole('dialog', { name: '撤销手机', exact: true });
  const text = await prompt.innerText();
  assert.ok(text.includes(local.phone) && !text.includes(other) && !text.includes(local.binding));
  await button(prompt, '取消').click();
  await prompt.waitFor({ state: 'hidden' });
  await rows.getByText(local.phone, { exact: true }).waitFor();
  const dialog = page.getByRole('dialog', { name: '连接手机', exact: true });
  await button(dialog, '完成').click();
  await dialog.waitFor({ state: 'hidden' });
}

async function inspect({ page, fixture, methods, ipc }, other, { check, block }) {
  const local = await snapshot(ipc, fixture);
  const evidence = { owner: false, accountDevice: false, listedDevice: false, boundPhone: false, cancelled: false };
  await page.route(address => address.pathname.startsWith('/daemon/request/'), route => {
    const method = decodeURIComponent(new URL(route.request().url()).pathname.split('/').at(-1));
    return forbidden(method) ? route.abort() : route.fallback();
  });
  await check('action', async () => {
    await account(page, local, evidence);
    assert.ok(!methods.some(forbidden));
  });
  let paired;
  await check('outcome', async () => {
    const back = button(page, '返回用户设置');
    if (await back.isVisible()) await back.click();
    const current = await devices(page);
    evidence.listedDevice = await matchesIdentifier(current, current.locator('.device-row__identity bdi'), local);
    paired = await inspectPhones(page, local, other);
    evidence.boundPhone = true;
    assert.ok(evidence.listedDevice);
    assert.ok(unchanged(local, await snapshot(ipc, fixture), methods));
  });
  if (!paired) {
    block('recovery', 'no verified local phone row');
    console.log('F04.06', evidence);
    return local;
  }
  await check('recovery', async () => {
    await cancel(page, local, other, paired.rows);
    await devices(page);
    const reopened = await inspectPhones(page, local, other);
    await button(reopened.dialog, '完成').click();
    await reopened.dialog.waitFor({ state: 'hidden' });
    assert.ok(unchanged(local, await snapshot(ipc, fixture), methods));
    evidence.cancelled = true;
  });
  console.log('F04.06', evidence);
  return local;
}

await product('F04.06', async controls => {
  const desktops = [];
  for (const phone of phones) {
    try {
      const other = phones.find(value => value !== phone);
      await desktop({ prepare: root => prepare(root, phone) }, async session => {
        desktops.push(await inspect(session, other, controls));
      });
    } catch {
      for (const step of ['action', 'outcome', 'recovery']) controls.block(step, 'desktop evidence unavailable');
      return;
    }
  }
  if (desktops.length !== 2 || !distinctDesktops(...desktops)) {
    for (const step of ['action', 'outcome', 'recovery']) controls.block(step, 'same-name samples unverified');
  }
});
