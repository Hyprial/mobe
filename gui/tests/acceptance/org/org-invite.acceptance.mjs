import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import test from 'node:test';
import { openOrganisation } from '../support/browser.mjs';
import { ipcCall } from '../support/daemon.mjs';
import { driverEnabled, recordNotRun, waitFor } from '../support/home.mjs';
import { assertNoCredentialLeak, withOrgApp } from './org-page.mjs';

async function beginInvite(app) {
  const { page } = app;
  await openOrganisation(page, 'invites');
  const form = page.getByRole('region', { name: /^邀请成员加入/ });
  await form.waitFor();
  assert.equal(await form.getByRole('textbox').count(), 0);
  assert.equal(app.sent('org.invite').length, 0);
  const compatibility = form.getByRole('switch', { name: '兼容旧版客户端' });
  assert.equal(await compatibility.count(), 0);
  assert.equal(await form.getByText(/每台设备需要一条新邀请/).count(), 1);
  const keys = [];
  const capture = (request) => {
    if (new URL(request.url()).pathname === '/daemon/request/org.invite') {
      const input = request.postDataJSON();
      keys.push([Object.keys(input ?? {}).sort(), input?.verifyAccount]);
    }
  };
  page.on('request', capture);
  try {
    await form.getByRole('button', { name: '生成邀请链接' }).click();
    await waitFor(() => app.answered('org.invite').length === 1, 'one invite response');
    assert.deepEqual(keys, [[['org', 'verifyAccount'], true]]);
    return form;
  } finally {
    page.off('request', capture);
  }
}

async function verifyInviteReceipt(app, gui) {
  assert.equal(app.answered('org.invite')[0].body?.ok, true);
  const receipt = app.page.getByRole('group', { name: '邀请链接已生成' });
  await receipt.waitFor();
  const link = await receipt.locator('code').first().textContent();
  assert.ok(typeof link === 'string' && link.startsWith('mobe://join#'), 'receipt contains a product invite');
  assert.ok(link.startsWith('mobe://join#v4.'));
  assert.equal(await receipt.getByRole('button', { name: '复制链接' }).count(), 1);
  await assertNoCredentialLeak(app, [gui.grant, ...gui.secrets, link]);
  await receipt.getByRole('button', { name: '关闭', exact: true }).last().click();
  await receipt.waitFor({ state: 'hidden' });
  assert.equal(await app.page.evaluate((credential) => document.body.textContent.includes(credential), link), false);
  assert.equal(app.sent('org.invite').length, 1);
}

const cases = [
  { driver: 'daemon', name: 'account verification needs login', options: { mode: 'normal' } },
  { driver: 'contract-mock', name: 'verified contract receipt', options: { mode: 'dev', scenario: 'success' } },
  { driver: 'contract-mock', name: 'narrow verified receipt', options: { mode: 'dev', scenario: 'success' } },
  { driver: 'daemon', name: 'network unavailable', options: { mode: 'normal' } },
  { driver: 'daemon', name: 'membership port fixture', options: { mode: 'normal', daemonOptions: { membershipDouble: true } } },
];

for (const { driver, name, options } of cases) {
  test(`owner invite through ${driver}: ${name}`, { timeout: 300_000 }, async () => {
    if (!driverEnabled(driver)) {
      recordNotRun(`org-invite ${driver} ${name}`, 'filtered by MOBE_ACCEPTANCE_DRIVERS');
      return;
    }
    const seed = async (daemon) => {
      const created = await ipcCall(daemon.socketPath, 'org.create', { name: 'invite-check', spaceId: randomUUID() });
      if (name === 'membership port fixture') {
        const legacy = await ipcCall(daemon.socketPath, 'org.invite', { org: created.org });
        assert.ok(legacy.link.startsWith('mobe://join#v3.'));
      } else if (name === 'network unavailable') {
        await assert.rejects(ipcCall(daemon.socketPath, 'org.invite', { org: created.org }), /MEMBERSHIP_NOT_INITIALIZED/);
      }
      return created;
    };
    await withOrgApp({ prefix: 'mobe-gui-invite-check-', seed, ...options }, async ({ gui, app }) => {
      if (name === 'narrow verified receipt') await app.page.setViewportSize({ width: 390, height: 844 });
      if (driver === 'contract-mock') await app.page.clock.setFixedTime(new Date('2026-11-02T10:00:00Z'));
      const form = await beginInvite(app);
      if (driver === 'daemon') {
        assert.equal(app.answered('org.invite')[0].body?.code, 'IDENTITY_UNBOUND');
        await form.getByRole('alert').getByText(/请先登录/).waitFor();
        assert.equal(await app.page.getByRole('group', { name: '邀请链接已生成' }).count(), 0);
        assert.equal(app.sent('org.invite').length, 1);
        assert.equal(app.sent('org.request_policy.set').length, 0);
      } else {
        await verifyInviteReceipt(app, gui);
      }
      assert.deepEqual(app.errors, []);
      await assertNoCredentialLeak(app, [gui.grant, ...gui.secrets]);
      process.stdout.write(`PASS org-invite ${driver}: ${name}\n`);
    });
  });
}
