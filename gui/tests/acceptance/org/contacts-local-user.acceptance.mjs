import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import test from 'node:test';
import { openContacts } from '../support/browser.mjs';
import { ipcCall } from '../support/daemon.mjs';
import { driverEnabled, recordNotRun } from '../support/home.mjs';
import { assertNoCredentialLeak, nextResponse, withOrgApp } from './org-page.mjs';

async function addLocalUser(app, owner) {
  const { page } = app;
  const initial = await nextResponse(page, 'identity.users.list', () => openContacts(page));
  assert.equal(initial.status, 200);
  const contacts = page.locator('[data-contacts-group="local-users"]');
  await contacts.getByRole('heading', { name: '本地用户' }).waitFor();
  await page.getByRole('button', { name: '新增本地用户', exact: true }).click();
  const form = page.getByRole('dialog', { name: '新增本地用户' });
  await form.getByLabel(/^用户账号/).fill(owner);
  const writes = [];
  const capture = (request) => {
    if (new URL(request.url()).pathname === '/daemon/request/identity.users.add') {
      writes.push(request.postDataJSON());
    }
  };
  page.on('request', capture);
  try {
    const [readback, receipt] = await Promise.all([
      nextResponse(page, 'identity.users.list', async () => {}),
      nextResponse(page, 'identity.users.add', () => form.getByRole('button', { name: '新增', exact: true }).click()),
    ]);
    assert.equal(receipt.status, 200);
    assert.equal(receipt.body?.ok, true);
    assert.equal(receipt.body.result.user.owner, owner);
    assert.deepEqual(writes, [{ kind: 'member', owner }]);
    assert.equal(readback.status, 200);
    assert.equal(readback.body?.result?.users.some((user) => user.kind === 'member' && user.owner === owner), true);
  } finally {
    page.off('request', capture);
  }
  await form.waitFor({ state: 'hidden' });
  await contacts.getByText(owner, { exact: true }).waitFor();
  assert.equal(await page.locator('[data-contacts-group="members"]').getByText(owner, { exact: true }).count(), 0);
  return initial.body?.result?.users.some((user) => user.owner === owner);
}

for (const driver of ['contract-mock', 'daemon']) {
  test(`local user registration through ${driver}`, { timeout: 300_000 }, async () => {
    if (!driverEnabled(driver)) {
      recordNotRun(`contacts-local-user ${driver}`, 'filtered by MOBE_ACCEPTANCE_DRIVERS');
      return;
    }
    const options = driver === 'contract-mock'
      ? { mode: 'dev', scenario: 'success' }
      : { mode: 'normal', seed: (daemon) => ipcCall(daemon.socketPath, 'org.create', { name: 'contacts-check', spaceId: randomUUID() }) };
    await withOrgApp({ prefix: 'mobe-gui-contacts-check-', ...options }, async ({ daemon, gui, app }) => {
      const owner = daemon ? 'local-contact@example.invalid' : 'example@test.invalid';
      const wasListed = await addLocalUser(app, owner);
      assert.equal(wasListed, driver === 'contract-mock');
      if (daemon) {
        const listed = await ipcCall(daemon.socketPath, 'identity.users.list', { kind: 'member' });
        assert.equal(listed.users.some((user) => user.kind === 'member' && user.owner === owner), true);
      }
      assert.deepEqual(app.errors, []);
      await assertNoCredentialLeak(app, [gui.grant, ...gui.secrets]);
      process.stdout.write(`PASS contacts-local-user ${driver}: one generated write and directory readback${daemon ? ', confirmed by IPC' : ' using contract examples'}\n`);
    });
  });
}
