/**
 * Decision record (O-U1/O-U2/O-U3/S3/S4 browser acceptance, 2026-11-05..2026-11-22; rewritten for GUI rework
 * P3, 2026-12-09)
 * - The OrgFS write, restore and file-list drops are gone with the editable files tab (owner #23). What stays
 *   unknown on the new page is the organisation writes and the list read behind them; each case drops one
 *   daemon response with the IPC proxy and checks that the page says it does not know, never retries, and
 *   never shows a success or an empty organisation in its place.
 * - O-U1 (`org.create` dropped): the dialog stays open with 结果未知 and 未自动重试, no success toast, one
 *   `org.create` reached the daemon, and the daemon lists the organisation.
 * - O-U2 (`org.list` dropped after `org.create`): the create succeeded, the follow-up list read did not. The
 *   page shows 组织读取失败 with 重新读取 and the pill offers 组织读取失败，重新读取, not 未加入组织 or
 *   加入 / 创建组织 (a bug found by this case and fixed in 551d0f244c); 重新读取 recovers the organisation.
 * - O-U3 (sub-organisation `org.create` dropped): the root organisation is seeded through the proxy's upstream
 *   socket so the seed is not the dropped call; the manage page's dialog reports the unknown result without a
 *   retry, and the daemon lists the sub-organisation.
 */

import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import test from 'node:test';
import { openOrganisation } from '../support/browser.mjs';
import { ipcCall } from '../support/daemon.mjs';
import { delay, driverEnabled, recordNotRun, waitFor } from '../support/home.mjs';
import { mainArea, manageTabs, openOrgDialog, shellPage, sidebarPill, withOrgApp } from './org-page.mjs';

const UNKNOWN_CREATE = '创建回执结果未知，未自动重试。组织已出现在列表中，无需再次创建。';
const dropCreate = { throughProxy: true, dropMethod: 'org.create' };

function daemonEnabled(name) {
  if (driverEnabled('daemon')) return true;
  recordNotRun(name, 'filtered by MOBE_ACCEPTANCE_DRIVERS');
  return false;
}

const posted = (daemon, method) => daemon.proxy.posts.filter((entry) => entry.method === method);

test('O-U1: a dropped org.create keeps the dialog with an unknown result and no retry', { timeout: 300_000 }, async () => {
  if (!daemonEnabled('org-unknown O-U1 daemon')) return;
  const unique = `ou1-${process.pid}-${Date.now()}`;
  await withOrgApp({ prefix: 'mobe-gui-org-unknown-create-', daemonOptions: dropCreate }, async ({ daemon, app }) => {
    const { page } = app;
    const dialog = await openOrgDialog(page);
    await dialog.getByRole('tab', { name: '创建', exact: true }).click();
    await dialog.getByLabel('组织名称').fill(unique);
    await dialog.getByRole('button', { name: '创建组织', exact: true }).click();
    await dialog.getByText(UNKNOWN_CREATE).waitFor();
    await delay(2_000);
    assert.equal(await dialog.isVisible(), true, 'the dialog stays open');
    assert.equal(await page.getByText(/已创建组织/).count(), 0, 'no success toast');
    assert.equal(app.sent('org.create').length, 1, 'the page sent org.create once');
    assert.equal(posted(daemon, 'org.create').length, 1, 'the daemon saw org.create once');
    assert.deepEqual(daemon.proxy.dropped.map((entry) => entry.method), ['org.create']);
    const listed = await ipcCall(daemon.upstreamPath, 'org.list', {});
    const { spaceId } = app.sent('org.create')[0].params;
    assert.equal(listed.orgs.some((org) => org.spaceId === spaceId && org.name === unique), true, 'the dropped create took effect');
    assert.equal(app.answered('org.list').at(-1).body.result.orgs.some((org) => org.spaceId === spaceId), true);
    await page.keyboard.press('Escape');
    await dialog.waitFor({ state: 'hidden' });
    assert.match(await sidebarPill(page).innerText(), new RegExp(unique));
    assert.deepEqual(app.errors, []);
    process.stdout.write('PASS org-unknown O-U1 daemon: dropped org.create is unknown, not retried, applied on the daemon\n');
  });
});

test('O-U2: a dropped org.list after a create shows a read failure that recovers, not an empty organisation', { timeout: 300_000 }, async () => {
  if (!daemonEnabled('org-unknown O-U2 daemon')) return;
  const unique = `ou2-${process.pid}-${Date.now()}`;
  const daemonOptions = { throughProxy: true, dropMethod: 'org.list', armAfterMethod: 'org.create' };
  await withOrgApp({ prefix: 'mobe-gui-org-unknown-list-', daemonOptions }, async ({ daemon, app }) => {
    const { page } = app;
    const main = mainArea(page);
    const dialog = await openOrgDialog(page);
    await dialog.getByRole('tab', { name: '创建', exact: true }).click();
    await dialog.getByLabel('组织名称').fill(unique);
    await dialog.getByRole('button', { name: '创建组织', exact: true }).click();
    await page.getByText(`已创建组织 ${unique} · OrgFS 空间已就绪`).waitFor();
    await waitFor(async () => daemon.proxy.dropped.length === 1, 'the follow-up org.list dropped', 20_000);
    await main.getByText('组织读取失败').waitFor();
    assert.equal(await shellPage(page), 'org');
    assert.equal(await main.getByText('先加入或创建一个组织，才能邀请成员').count(), 0, 'not the empty state');
    await page.locator('.app-sidebar').getByRole('button', { name: '组织读取失败，重新读取' }).waitFor();
    assert.equal(await page.locator('.app-sidebar').getByRole('button', { name: '加入 / 创建组织' }).count(), 0);

    await main.getByRole('button', { name: '重新读取', exact: true }).click();
    await main.getByRole('heading', { level: 1, name: unique, exact: true }).waitFor();
    await waitFor(async () => (await sidebarPill(page).getAttribute('aria-label')) === '当前组织，点击切换', 'pill recovers', 10_000);
    assert.equal(posted(daemon, 'org.create').length, 1, 'org.create is not replayed');
    assert.deepEqual(daemon.proxy.dropped.map((entry) => entry.method), ['org.list']);
    assert.deepEqual(app.errors, []);
    process.stdout.write('PASS org-unknown O-U2 daemon: dropped list read shows 组织读取失败 and recovers on 重新读取\n');
  });
});

test('O-U3: a dropped sub-organisation org.create is unknown and not retried', { timeout: 300_000 }, async () => {
  if (!daemonEnabled('org-unknown O-U3 daemon')) return;
  const unique = `ou3-${process.pid}-${Date.now()}`;
  const sub = `${unique}-team`;
  const seed = (daemon) => ipcCall(daemon.upstreamPath, 'org.create', { name: unique, spaceId: randomUUID() });
  await withOrgApp({ prefix: 'mobe-gui-org-unknown-sub-', daemonOptions: dropCreate, seed }, async ({ daemon, app }) => {
    const { page } = app;
    const main = mainArea(page);
    await openOrganisation(page, 'members');
    await main.getByRole('button', { name: '编辑组织', exact: true }).click();
    await manageTabs(page).locator('[data-tab-id="sub-orgs"]').click();
    await main.getByRole('button', { name: '新建子组织', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: `在 ${unique} 下新建子组织` });
    await dialog.getByLabel('子组织名称').fill(sub);
    await dialog.getByRole('button', { name: '新建子组织', exact: true }).click();
    await waitFor(async () => daemon.proxy.dropped.length === 1, 'the sub-organisation create dropped', 20_000);
    await dialog.getByText(/结果未知/).waitFor();
    const alert = await dialog.getByText(/结果未知/).innerText();
    assert.match(alert, /未自动重试/);
    await delay(2_000);
    assert.equal(app.sent('org.create').length, 1, 'the page sent org.create once');
    assert.equal(posted(daemon, 'org.create').length, 1, 'the daemon saw the sub-organisation create once');
    const listed = await ipcCall(daemon.upstreamPath, 'org.list', {});
    const { spaceId } = app.sent('org.create')[0].params;
    assert.equal(listed.orgs.some((org) => org.spaceId === spaceId && org.name === sub), true, 'the dropped create took effect');
    assert.deepEqual(app.errors, []);
    process.stdout.write(`EVIDENCE org-unknown O-U3 ${JSON.stringify({ alert })}\n`);
    process.stdout.write('PASS org-unknown O-U3 daemon: dropped sub-organisation create is unknown and not retried\n');
  });
});

test('O-U4: the empty chooser observes a later membership without a reload or a browser write', { timeout: 150_000 }, async () => {
  if (!daemonEnabled('org-unknown O-U4 daemon')) return;
  await withOrgApp({ prefix: 'late-org-' }, async ({ daemon, app }) => {
    const { page } = app;
    const unique = `late-${Date.now()}`;
    const spaceId = randomUUID();
    await sidebarPill(page).waitFor();
    await waitFor(async () => app.answered('org.list').at(-1)?.body.result?.orgs.length === 0, 'original list is empty', 10_000);
    await ipcCall(daemon.upstreamPath, 'org.create', { name: unique, spaceId });
    await waitFor(async () => (await sidebarPill(page).innerText()).includes(unique), 'new membership visible', 15_000);
    assert.equal(app.answered('org.list').at(-1).body.result.orgs.some((row) => row.spaceId === spaceId), true);
    assert.equal(app.sent('org.create').length + app.sent('org.join').length, 0);
    assert.deepEqual(app.errors, []);
  });
});
