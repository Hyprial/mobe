/**
 * Decision record (M1/S1/S3/S4 browser acceptance, 2026-11-05..2026-11-22; rewritten for GUI rework P3,
 * 2026-12-09)
 * - `org-create` creates an organisation the way a person does on the new page: the sidebar pill opens the
 *   join-or-create dialog, an invalid name is refused in place without a request, and a valid one sends one
 *   `org.create` whose isolated-daemon result keeps the nullable publication (`tailnetInitialized: false`,
 *   `published: null`, `devicePublished: null`). The page then lands on the new organisation with the owner
 *   listed as 所有者 · 我, the tabs 概览 成员 子组织 机器 文件 邀请 and no 拓扑 (owner #19), and the daemon's
 *   `orgfs.members` holds the owner. A second create of the same name from the switcher is idempotent:
 *   `existed: true`, the same space, one `org.list` row.
 * - `org-sub-create-delete` creates a sub-organisation from the manage page (`org.create {org, parent}`) and
 *   deletes it with the two-step `org.delete`: a preview, the typed name enabling 确认删除, then a confirm bound
 *   to the preview's `operationId` that ends in `complete` and drops the row and the daemon's `org.list` entry.
 * - The old workspace's OrgFS editing, trash, purge and statistics checks are gone with those surfaces
 *   (owner #19-#23); the files tab is a read-only list and is covered in `org-surfaces`.
 * - The `contract-mock` leg runs the `success` scenario: a signed-in principal and the one owner organisation
 *   `group-mobe-dev`. Creating `mobe-dev` selects the contract example `created-and-published`
 *   (`org` is its selector), and the stateless list re-read still holds that row, so the page lands on it.
 *   It checks the local name refusal, the one request and its params, the toast, the heading, the pill and the
 *   tabs. Idempotency and the owner's OrgFS membership are daemon state and stay in the daemon leg.
 * - On the mock the 成员 tab is absent, by the page's rule that a tab without data is not drawn: the contract's
 *   `orgfs.spaces` example lists only `example-space`, not the `space-mobe-dev` of the `org.list` example, so the
 *   space owner is unknown and the member list is null (measured 2026-12-09). The leg asserts that cause, not
 *   just the tab list.
 * - The mock leg cannot start from no organisation. The launcher selects one whole scenario
 *   (`MOBE_GUI_CONTRACT_MOCK_SCENARIO`), and the only `onboarding.status` example in the `empty` scenario,
 *   where `org.list` returns `no-joined-orgs`, is `fresh-bootstrap` with `authenticated=false`, so the shell
 *   shows the login page. Mixing a signed-in status with an empty list needs per-method selection in the
 *   Python launcher, outside the GUI slice; the empty pill is covered by the daemon leg.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { openOrganisation } from '../support/browser.mjs';
import { ipcCall } from '../support/daemon.mjs';
import { OWNER, driverEnabled, recordNotRun, waitFor } from '../support/home.mjs';
import {
  assertNoCredentialLeak,
  mainArea,
  manageTabs,
  nextResponse,
  openOrgDialog,
  orgTabNames,
  shellPage,
  sidebarPill,
  withOrgApp,
} from './org-page.mjs';

const ORG_TABS = ['概览', '成员', '子组织', '机器', '文件', '邀请'];
const MOCK_NAME = 'mobe-dev';
const MOCK_ORG = `group-${MOCK_NAME}`;
const mode = process.env.MOBE_ORG_CREATE_MODE === 'normal' ? 'normal' : 'dev';

test('org-create: the pill creates an organisation, the page shows it, and a second create is idempotent', { timeout: 300_000 }, async () => {
  if (!driverEnabled('contract-mock')) {
    recordNotRun('org-create contract-mock', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
  } else {
    await withOrgApp({ prefix: 'mobe-gui-org-create-mock-', mode, scenario: 'success' }, async ({ gui, app }) => {
      const { page } = app;
      await waitFor(async () => app.answered('org.list').length > 0, 'org.list read', 15_000);
      const listed = app.answered('org.list')[0].body?.result?.orgs?.map((org) => org.org);
      assert.deepEqual(listed, [MOCK_ORG]);
      const dialog = await openOrgDialog(page);
      const pillLabel = await sidebarPill(page).getAttribute('aria-label');

      await dialog.getByLabel('组织名称').fill('Bad Name');
      await dialog.getByRole('button', { name: '创建组织', exact: true }).click();
      await dialog.getByText('只能使用小写字母、数字和连字符').waitFor();
      assert.equal(app.sent('org.create').length, 0, 'an invalid name sends nothing');

      await dialog.getByLabel('组织名称').fill(MOCK_NAME);
      const created = await nextResponse(page, 'org.create', () =>
        dialog.getByRole('button', { name: '创建组织', exact: true }).click());
      assert.equal(created.status, 200);
      assert.equal(created.body?.ok, true);
      assert.equal(created.body.result.org, MOCK_ORG);
      assert.equal(created.body.result.existed, false);
      await page.getByText(`已创建组织 ${MOCK_NAME} · OrgFS 空间已就绪`).waitFor();
      await dialog.waitFor({ state: 'hidden' });
      assert.deepEqual(app.sent('org.create').map((entry) => entry.params), [{ org: MOCK_ORG }]);

      const main = mainArea(page);
      await main.getByRole('heading', { level: 1, name: MOCK_NAME, exact: true }).waitFor();
      assert.equal(await shellPage(page), 'org');
      await waitFor(async () => (await sidebarPill(page).getAttribute('aria-label')) === '当前组织，点击切换', 'pill shows the organisation', 10_000);
      assert.match(await sidebarPill(page).innerText(), new RegExp(MOCK_NAME));
      const spaceIds = app.answered('orgfs.spaces').flatMap((entry) => entry.body?.result?.spaces?.map((space) => space.space_id) ?? []);
      assert.equal(spaceIds.length > 0, true, 'orgfs.spaces was read');
      assert.equal(spaceIds.includes(created.body.result.spaceId), false, 'the contract spaces example does not hold the new space');
      assert.deepEqual(await orgTabNames(page), ORG_TABS.filter((tab) => tab !== '成员'));

      await assertNoCredentialLeak(app, [gui.grant, ...gui.secrets]);
      assert.deepEqual(app.errors, []);
      process.stdout.write(`EVIDENCE org-create contract-mock ${JSON.stringify({ pillLabel, spaceIds, created: created.body.result })}\n`);
      process.stdout.write('PASS org-create contract-mock: success scenario, invalid name refused locally, contract example create lands on the organisation page\n');
    });
  }
  if (!driverEnabled('daemon')) {
    recordNotRun('org-create daemon', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withOrgApp({ prefix: 'mobe-gui-org-create-', mode }, async ({ daemon, gui, app }) => {
    const { page } = app;
    const unique = `ui-${process.pid}-${Date.now()}`;
    const dialog = await openOrgDialog(page);
    assert.equal(await sidebarPill(page).innerText(), '加入 / 创建组织');

    await dialog.getByLabel('组织名称').fill('Bad Name');
    await dialog.getByRole('button', { name: '创建组织', exact: true }).click();
    await dialog.getByText('只能使用小写字母、数字和连字符').waitFor();
    assert.equal(app.sent('org.create').length, 0, 'an invalid name sends nothing');

    await dialog.getByLabel('组织名称').fill(unique);
    const created = await nextResponse(page, 'org.create', () =>
      dialog.getByRole('button', { name: '创建组织', exact: true }).click());
    assert.equal(created.status, 200);
    assert.equal(created.body?.ok, true);
    const result = created.body.result;
    assert.equal(result.org, `group-${unique}`);
    assert.equal(result.existed, false);
    assert.equal(result.tailnetInitialized, false);
    assert.equal(result.published, null);
    assert.equal(result.devicePublished, null);
    await page.getByText(`已创建组织 ${unique} · OrgFS 空间已就绪`).waitFor();
    await dialog.waitFor({ state: 'hidden' });
    assert.deepEqual(app.sent('org.create').map((entry) => entry.params), [{ org: `group-${unique}` }]);

    const main = mainArea(page);
    await main.getByRole('heading', { level: 1, name: unique, exact: true }).waitFor();
    assert.equal(await shellPage(page), 'org');
    await main.getByText(`OrgFS 空间 · /group-${unique}`).waitFor();
    await waitFor(async () => (await sidebarPill(page).getAttribute('aria-label')) === '当前组织，点击切换', 'pill shows the organisation', 10_000);
    assert.match(await sidebarPill(page).innerText(), new RegExp(unique));
    assert.deepEqual(await orgTabNames(page), ORG_TABS);
    await waitFor(async () => /所有者 · 我/.test(await main.innerText()), 'owner row 所有者 · 我', 10_000);
    assert.match(await main.innerText(), new RegExp(OWNER));
    const members = await ipcCall(daemon.socketPath, 'orgfs.members', { spaceId: result.spaceId });
    assert.equal(members.members.some((member) => member.user === `user:${OWNER}`), true);

    const again = await openOrgDialog(page);
    await again.getByLabel('组织名称').fill(unique);
    const duplicate = await nextResponse(page, 'org.create', () =>
      again.getByRole('button', { name: '创建组织', exact: true }).click());
    assert.equal(duplicate.status, 200);
    assert.equal(duplicate.body?.result?.existed, true);
    assert.equal(duplicate.body?.result?.spaceId, result.spaceId);
    await again.waitFor({ state: 'hidden' });
    assert.equal(app.sent('org.create').length, 2, 'one org.create per submit, no retry');
    const listed = await ipcCall(daemon.socketPath, 'org.list', {});
    assert.equal(listed.orgs.filter((org) => org.org === `group-${unique}`).length, 1, 'no second space');

    await assertNoCredentialLeak(app, [gui.grant, ...gui.secrets]);
    assert.deepEqual(app.errors, []);
    process.stdout.write(`EVIDENCE org-create daemon ${JSON.stringify({ unique, created: result, duplicate: duplicate.body.result })}\n`);
    process.stdout.write('PASS org-create daemon: pill create, invalid name refused locally, nullable publication, owner row, idempotent create\n');
  });
});

test('org-sub-create-delete: the manage page creates a sub-organisation and deletes it in two steps', { timeout: 300_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('org-sub-create-delete daemon', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  const unique = `sub-${process.pid}-${Date.now()}`;
  const root = `group-${unique}`;
  const sub = `${unique}-team`;
  const seed = (daemon) => ipcCall(daemon.socketPath, 'org.create', { org: root });
  await withOrgApp({ prefix: 'mobe-gui-org-sub-', mode, seed }, async ({ daemon, gui, app }) => {
    const { page } = app;
    const main = mainArea(page);
    await openOrganisation(page, 'members');
    await main.getByRole('button', { name: '编辑组织', exact: true }).click();
    await main.getByRole('region', { name: `管理组织 · ${unique}` }).waitFor();
    assert.equal(await shellPage(page), 'org-manage');
    await manageTabs(page).locator('[data-tab-id="sub-orgs"]').click();

    await main.getByRole('button', { name: '新建子组织', exact: true }).click();
    const createDialog = page.getByRole('dialog', { name: `在 ${unique} 下新建子组织` });
    await createDialog.getByLabel('子组织名称').fill(sub);
    const created = await nextResponse(page, 'org.create', () =>
      createDialog.getByRole('button', { name: '新建子组织', exact: true }).click());
    assert.equal(created.status, 200);
    assert.deepEqual(app.sent('org.create').map((entry) => entry.params), [{ org: `group-${sub}`, parent: root }]);
    const row = main.getByRole('button', { name: new RegExp(`^${sub}`) });
    await row.waitFor();

    await row.click();
    await main.getByRole('complementary', { name: `子组织 ${sub}` }).getByRole('button', { name: '删除子组织', exact: true }).click();
    const deleteDialog = page.getByRole('dialog', { name: `删除子组织 ${sub}` });
    await deleteDialog.waitFor();
    const confirm = deleteDialog.getByRole('button', { name: '确认删除', exact: true });
    await waitFor(async () => app.answered('org.delete').length === 1, 'org.delete preview', 15_000);
    assert.equal(await confirm.isDisabled(), true, 'confirm waits for the typed name');
    await deleteDialog.getByLabel('输入子组织名确认').fill(sub);
    await waitFor(async () => !(await confirm.isDisabled()), 'confirm enabled by the typed name', 10_000);
    await confirm.click();
    await waitFor(async () => app.answered('org.delete').length === 2, 'org.delete confirm', 15_000);
    await deleteDialog.waitFor({ state: 'hidden' });
    await row.waitFor({ state: 'detached' });

    const deletes = app.answered('org.delete');
    assert.deepEqual(deletes.map((entry) => entry.status), [200, 200]);
    assert.deepEqual(deletes.map((entry) => entry.body?.result?.phase), ['pending-confirmation', 'complete']);
    const params = app.sent('org.delete').map((entry) => entry.params);
    assert.deepEqual(params[0], { org: `group-${sub}` });
    assert.deepEqual(params[1], { org: `group-${sub}`, confirmed: true, operationId: deletes[0].body.result.operationId });
    const listed = await ipcCall(daemon.socketPath, 'org.list', {});
    assert.equal(listed.orgs.some((org) => org.org === `group-${sub}`), false, 'the daemon dropped the sub-organisation');
    assert.equal(listed.orgs.some((org) => org.org === root), true, 'the root organisation stays');

    await assertNoCredentialLeak(app, [gui.grant, ...gui.secrets]);
    assert.deepEqual(app.errors, []);
    process.stdout.write(`EVIDENCE org-sub-create-delete daemon ${JSON.stringify({ sub, deletes: deletes.map((entry) => entry.body?.result?.phase) })}\n`);
    process.stdout.write('PASS org-sub-create-delete daemon: sub-org create with parent, preview, typed confirm, complete\n');
  });
});
