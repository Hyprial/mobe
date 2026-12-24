/**
 * Decision record (M1/S1/S3/S4 browser acceptance, 2026-11-05..2026-11-22; rewritten for GUI rework P3,
 * 2026-12-09)
 * - `org-create` creates an organisation the way a person does on the new page: the sidebar pill opens the
 *   join-or-create dialog, an invalid name is refused in place without a request, and a valid one sends one
 *   `org.create` whose isolated-daemon result keeps the nullable publication (`tailnetInitialized: false`,
 *   `published: null`, `devicePublished: null`). The page then lands on the new organisation with the owner
 *   listed as 所有者 · 我, the tabs 概览 成员 子组织 机器 文件 and no 拓扑 (owner #19), and the daemon's
 *   `orgfs.members` holds the owner. Two distinct create intents may share a name.
 * - `org-sub-create-delete` creates a sub-organisation from the manage page with its parent's stable key and
 *   deletes it with the two-step `org.delete`: a preview, the typed name enabling 确认删除, then a confirm bound
 *   to the preview's `operationId` that ends in `complete` and drops the row and the daemon's `org.list` entry.
 * - The old workspace's OrgFS editing, trash, purge and statistics checks are gone with those surfaces
 *   (owner #19-#23); the files tab is a read-only list and is covered in `org-surfaces`.
 * - The `contract-mock` leg runs the `success` scenario: a signed-in principal and the one owner organisation
 *   from the contract. Pin the caller's next UUID to the declared example for the stateless mock only.
 *   It checks the local name refusal, the one request and its params, the toast, the heading, the pill and the
 *   tabs. Duplicate names, renaming and the owner's OrgFS membership are checked on the daemon.
 * - The mock needs one consistent directory identity across list, create, members, spaces and network.
 * - The mock leg cannot start from no organisation. The launcher selects one whole scenario
 *   (`MOBE_GUI_CONTRACT_MOCK_SCENARIO`), and the only `onboarding.status` example in the `empty` scenario,
 *   where `org.list` returns `no-joined-orgs`, is `fresh-bootstrap` with `authenticated=false`, so the shell
 *   shows the login page. Mixing a signed-in status with an empty list needs per-method selection in the
 *   Python launcher, outside the GUI slice; the empty pill is covered by the daemon leg.
 */

import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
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
  orgTabs,
  shellPage,
  sidebarPill,
  withOrgApp,
} from './org-page.mjs';

const ORG_TABS = ['概览', '成员', '子组织', '机器', '文件', '邀请'];
const MOCK_NAME = 'mobe dev';
const mode = process.env.MOBE_ORG_CREATE_MODE === 'normal' ? 'normal' : 'dev';

test('org-create: the pill creates distinct organisations with the same display name', { timeout: 300_000 }, async () => {
  if (!driverEnabled('contract-mock')) {
    recordNotRun('org-create contract-mock', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
  } else {
    await withOrgApp({ prefix: 'mobe-gui-org-create-mock-', mode, scenario: 'success' }, async ({ gui, app }) => {
      const { page } = app;
      await waitFor(async () => app.answered('org.list').length > 0, 'org.list read', 15_000);
      const listed = app.answered('org.list')[0].body.result.orgs;
      assert.equal(listed.length, 1);
      const { spaceId, org } = listed[0];
      assert.equal(org, `group-${spaceId}`);
      assert.equal(listed[0].name, MOCK_NAME);
      const dialog = await openOrgDialog(page);
      await dialog.getByRole('tab', { name: '创建', exact: true }).click();
      const pillLabel = await sidebarPill(page).getAttribute('aria-label');

      await dialog.getByLabel('组织名称').fill('   ');
      await dialog.getByRole('button', { name: '创建组织', exact: true }).click();
      await dialog.getByText('请填写组织名称').waitFor();
      assert.equal(app.sent('org.create').length, 0, 'an invalid name sends nothing');

      await dialog.getByLabel('组织名称').fill(MOCK_NAME);
      await page.evaluate((id) => {
        Object.defineProperty(crypto, 'randomUUID', {
          configurable: true,
          value() {
            delete crypto.randomUUID;
            return id;
          },
        });
      }, spaceId);
      const created = await nextResponse(page, 'org.create', () =>
        dialog.getByRole('button', { name: '创建组织', exact: true }).click());
      assert.equal(created.status, 200);
      assert.equal(created.body?.ok, true);
      assert.equal(created.body.result.org, org);
      assert.equal(created.body.result.existed, false);
      await page.getByText(`已创建组织 ${MOCK_NAME} · OrgFS 空间已就绪`).waitFor();
      await dialog.waitFor({ state: 'hidden' });
      assert.deepEqual(app.sent('org.create').map((entry) => entry.params), [{ name: MOCK_NAME, spaceId }]);

      const main = mainArea(page);
      await main.getByRole('heading', { level: 1, name: MOCK_NAME, exact: true }).waitFor();
      assert.equal(await shellPage(page), 'org');
      await waitFor(async () => (await sidebarPill(page).getAttribute('aria-label')) === '当前组织，点击切换', 'pill shows the organisation', 10_000);
      assert.match(await sidebarPill(page).innerText(), new RegExp(MOCK_NAME));
      const spaceIds = app.answered('orgfs.spaces').flatMap((entry) => entry.body?.result?.spaces?.map((space) => space.space_id) ?? []);
      assert.equal(spaceIds.length > 0, true, 'orgfs.spaces was read');
      assert.ok(spaceIds.includes(created.body.result.spaceId), 'the contract spaces example includes the directory');
      assert.deepEqual(await orgTabNames(page), ORG_TABS);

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
    const unique = `研发 设计 ${Date.now()}`;
    const dialog = await openOrgDialog(page);
    await dialog.getByRole('tab', { name: '创建', exact: true }).click();
    assert.equal(await sidebarPill(page).innerText(), '加入 / 创建组织');

    await dialog.getByLabel('组织名称').fill('   ');
    await dialog.getByRole('button', { name: '创建组织', exact: true }).click();
    await dialog.getByText('请填写组织名称').waitFor();
    assert.equal(app.sent('org.create').length, 0, 'an invalid name sends nothing');

    await dialog.getByLabel('组织名称').fill(unique);
    const created = await nextResponse(page, 'org.create', () =>
      dialog.getByRole('button', { name: '创建组织', exact: true }).click());
    assert.equal(created.status, 200);
    assert.equal(created.body?.ok, true);
    const result = created.body.result;
    assert.equal(result.name, unique);
    assert.equal(result.org, `group-${result.spaceId}`);
    assert.equal(result.existed, false);
    assert.equal(result.tailnetInitialized, false);
    assert.equal(result.published, null);
    assert.equal(result.devicePublished, null);
    await page.getByText(`已创建组织 ${unique} · OrgFS 空间已就绪`).waitFor();
    await dialog.waitFor({ state: 'hidden' });
    assert.deepEqual(app.sent('org.create').map((entry) => entry.params), [{ name: unique, spaceId: result.spaceId }]);

    const main = mainArea(page);
    await main.getByRole('heading', { level: 1, name: unique, exact: true }).waitFor();
    assert.equal(await shellPage(page), 'org');
    assert.equal(await main.getByText(result.spaceId, { exact: false }).count(), 0);
    await waitFor(async () => (await sidebarPill(page).getAttribute('aria-label')) === '当前组织，点击切换', 'pill shows the organisation', 10_000);
    assert.match(await sidebarPill(page).innerText(), new RegExp(unique));
    assert.deepEqual(await orgTabNames(page), ORG_TABS);
    await waitFor(async () => /所有者 · 我/.test(await main.innerText()), 'owner row 所有者 · 我', 10_000);
    assert.match(await main.innerText(), new RegExp(OWNER));
    const members = await ipcCall(daemon.socketPath, 'orgfs.members', { spaceId: result.spaceId });
    assert.equal(members.members.some((member) => member.user === `user:${OWNER}`), true);

    const again = await openOrgDialog(page);
    await again.getByRole('tab', { name: '创建', exact: true }).click();
    await again.getByLabel('组织名称').fill(unique);
    const duplicate = await nextResponse(page, 'org.create', () =>
      again.getByRole('button', { name: '创建组织', exact: true }).click());
    assert.equal(duplicate.status, 200);
    assert.equal(duplicate.body.result.existed, false);
    assert.notEqual(duplicate.body.result.spaceId, result.spaceId);
    assert.equal(duplicate.body.result.name, unique);
    await again.waitFor({ state: 'hidden' });
    assert.equal(app.sent('org.create').length, 2, 'one org.create per submit, no retry');
    const listed = await ipcCall(daemon.socketPath, 'org.list', {});
    assert.deepEqual(new Set(listed.orgs.filter((org) => org.name === unique).map((org) => org.spaceId)),
      new Set([result.spaceId, duplicate.body.result.spaceId]));

    await orgTabs(page).locator('[data-tab-id="members"]').click();
    await main.getByRole('button', { name: '编辑组织', exact: true }).click();
    await manageTabs(page).locator('[data-tab-id="basics"]').click();
    await main.getByRole('button', { name: '编辑名称', exact: true }).click();
    const changed = `新名称 / ${unique}`;
    await main.getByLabel('组织名称').fill(changed);
    const renamed = await nextResponse(page, 'org.rename', () =>
      main.getByRole('button', { name: '保存名称', exact: true }).click());
    assert.equal(renamed.status, 200);
    assert.deepEqual(renamed.body.result, { spaceId: duplicate.body.result.spaceId, name: changed });
    await main.getByRole('region', { name: `管理组织 · ${changed}` }).waitFor();
    assert.equal(await sidebarPill(page).locator('.org-pill__name').innerText(), changed);
    const refreshed = await ipcCall(daemon.socketPath, 'org.list', {});
    assert.equal(refreshed.orgs.find((row) => row.spaceId === result.spaceId)?.name, unique);
    assert.equal(refreshed.orgs.find((row) => row.spaceId === duplicate.body.result.spaceId)?.name, changed);

    await assertNoCredentialLeak(app, [gui.grant, ...gui.secrets]);
    assert.deepEqual(app.errors, []);
    process.stdout.write(`EVIDENCE org-create daemon ${JSON.stringify({ unique, created: result, duplicate: duplicate.body.result })}\n`);
    process.stdout.write('PASS org-create daemon with two distinct IDs for one display name\n');
  });
});

test('org-sub-create-delete: the manage page creates a sub-organisation and deletes it in two steps', { timeout: 300_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('org-sub-create-delete daemon', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  const unique = `sub-${process.pid}-${Date.now()}`;
  const rootSpaceId = randomUUID();
  const root = `group-${rootSpaceId}`;
  const sub = `${unique}-team`;
  const seed = (daemon) => ipcCall(daemon.socketPath, 'org.create', { name: unique, spaceId: rootSpaceId });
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
    const { org: child, spaceId } = created.body.result;
    assert.equal(child, `group-${spaceId}`);
    assert.deepEqual(app.sent('org.create').map((entry) => entry.params), [{ name: sub, spaceId, parent: root }]);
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
    assert.deepEqual(params[0], { org: child });
    assert.deepEqual(params[1], { org: child, confirmed: true, operationId: deletes[0].body.result.operationId });
    const listed = await ipcCall(daemon.socketPath, 'org.list', {});
    assert.equal(listed.orgs.some((org) => org.org === child), false, 'the daemon dropped the sub-organisation');
    assert.equal(listed.orgs.some((org) => org.org === root), true, 'the root organisation stays');

    await assertNoCredentialLeak(app, [gui.grant, ...gui.secrets]);
    assert.deepEqual(app.errors, []);
    process.stdout.write(`EVIDENCE org-sub-create-delete daemon ${JSON.stringify({ sub, deletes: deletes.map((entry) => entry.body?.result?.phase) })}\n`);
    process.stdout.write('PASS org-sub-create-delete daemon: sub-org create with parent, preview, typed confirm, complete\n');
  });
});
