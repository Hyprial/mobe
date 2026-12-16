import assert from 'node:assert/strict';
import test from 'node:test';
import { openContacts } from '../support/browser.mjs';
import { driverEnabled, recordNotRun, waitFor } from '../support/home.mjs';
import { withOrgApp } from './org-page.mjs';

test('Contacts shows the organization owner in the Contract Mock success scenario', { timeout: 300_000 }, async () => {
  if (!driverEnabled('contract-mock')) {
    recordNotRun('contacts-members contract-mock', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withOrgApp({ prefix: 'mobe-gui-contacts-members-', mode: 'normal', scenario: 'success' }, async ({ app }) => {
    const { page } = app;
    await openContacts(page);
    const members = page.locator('[data-contacts-group="members"]');
    await members.getByRole('heading', { name: '成员 · mobe dev', exact: true }).waitFor();
    const owner = members.getByRole('list').getByText('alice', { exact: true });
    const error = members.getByText('成员读取失败', { exact: true });
    await waitFor(async () => await owner.isVisible() || await error.isVisible(), 'organization member result');
    assert.equal(await error.count(), 0, 'the Contacts members section shows 成员读取失败');
    assert.equal(await owner.isVisible(), true, 'the organization owner is visible in Contacts');
    assert.deepEqual(app.errors, []);
  });
});
