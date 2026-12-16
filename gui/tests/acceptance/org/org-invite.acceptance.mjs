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
  await page.locator('[data-org-section="invites"]').getByRole('button', { name: '生成邀请链接' }).click();
  const form = page.getByRole('dialog', { name: /^邀请成员加入/ });
  await form.waitFor();
  assert.equal(await form.getByRole('textbox').count(), 0);
  assert.equal(app.sent('org.invite').length, 0);
  const compatibility = form.getByRole('switch', { name: '兼容旧版客户端' });
  assert.equal(await compatibility.isChecked(), false);
  await compatibility.click();
  assert.equal(await compatibility.isChecked(), true);
  const keys = [];
  const capture = (request) => {
    if (new URL(request.url()).pathname === '/daemon/request/org.invite') {
      keys.push(Object.keys(request.postDataJSON() ?? {}).sort());
    }
  };
  page.on('request', capture);
  try {
    await form.getByRole('button', { name: '生成邀请链接' }).click();
    await waitFor(() => app.answered('org.invite').length === 1, 'one invite response');
    assert.deepEqual(keys, [['org']]);
    return form;
  } finally {
    page.off('request', capture);
  }
}

async function verifyInviteReceipt(app, gui) {
  assert.equal(app.answered('org.invite')[0].body?.ok, true);
  const receipt = app.page.getByRole('dialog', { name: '邀请链接已生成' });
  await receipt.waitFor();
  const link = await receipt.locator('code').first().textContent();
  assert.ok(typeof link === 'string' && link.startsWith('mobe://join#'), 'receipt contains a product invite');
  assert.equal(await receipt.getByRole('button', { name: '复制链接' }).count(), 1);
  await assertNoCredentialLeak(app, [gui.grant, ...gui.secrets, link]);
  await receipt.getByRole('button', { name: '关闭', exact: true }).last().click();
  await receipt.waitFor({ state: 'hidden' });
  assert.equal(await app.page.evaluate((credential) => document.body.textContent.includes(credential), link), false);
  assert.equal(app.sent('org.invite').length, 1);
}

const cases = [
  { driver: 'contract-mock', name: 'contract receipt', options: { mode: 'dev', scenario: 'success' } },
  { driver: 'daemon', name: 'network unavailable', options: { mode: 'normal' } },
  { driver: 'daemon', name: 'membership port fixture', options: { mode: 'normal', daemonOptions: { membershipDouble: true } } },
];

for (const { driver, name, options } of cases) {
  test(`unbound invite through ${driver}: ${name}`, { timeout: 300_000 }, async () => {
    if (!driverEnabled(driver)) {
      recordNotRun(`org-invite ${driver} ${name}`, 'filtered by MOBE_ACCEPTANCE_DRIVERS');
      return;
    }
    const seed = (daemon) => ipcCall(daemon.socketPath, 'org.create', { name: 'invite-check', spaceId: randomUUID() });
    await withOrgApp({ prefix: 'mobe-gui-invite-check-', seed, ...options }, async ({ gui, app }) => {
      const form = await beginInvite(app);
      if (name === 'network unavailable') {
        assert.equal(app.answered('org.invite')[0].body?.code, 'MEMBERSHIP_NOT_INITIALIZED');
        await form.getByRole('alert').getByText(/组织网络尚未就绪/).waitFor();
        assert.equal(await app.page.getByRole('dialog', { name: '邀请链接已生成' }).count(), 0);
        assert.equal(app.sent('org.invite').length, 1);
      } else {
        await verifyInviteReceipt(app, gui);
      }
      assert.deepEqual(app.errors, []);
      await assertNoCredentialLeak(app, [gui.grant, ...gui.secrets]);
      process.stdout.write(`PASS org-invite ${driver}: ${name}\n`);
    });
  });
}
