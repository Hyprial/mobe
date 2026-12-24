/**
 * Decision record (2026-11-09/S3/S4 browser acceptance, 2026-11-09..2026-11-22; rewritten for GUI rework P3,
 * 2026-12-09)
 * - Under `MOBE_NETWORK_ISOLATED=1` (`4cd766296`), the seeded organisation is local-only and the network-backed
 *   writes (`org.remove`) fail typed with 组织网络尚未就绪.
 * - Seed an organisation, notes.txt and a sub-organisation through the real daemon. Confirm orgfs.invite is
 *   refused on its directory, then stop the daemon and seed an existing directory member offline. The restarted
 *   daemon serves the browser without a network or any fixture request handlers. The new page reads back 概览,
 *   成员 with the owner and member, 子组织 with the sub-organisation led by me, 机器 empty, and 文件 without 新建.
 * - The manage page's roster opens the member sheet; 移出组织 sends one `org.remove` preview, shows its typed
 *   failure, keeps 确认移除 disabled and never sends a confirm.
 * - An invalid invitation triggers one `org.join.preview` from the switcher. The page reports the refusal,
 *   sends no confirmation and keeps the link out of URLs, storage, cookies and recorded request bodies.
 * - The invite tab is not checked here yet: the userless invitation (owner 2026-12-09) replaces the account
 *   field, and its case is written against that contract once it reaches this branch.
 * - The old workspace's file move, machines and settings segments, `org.fetch` sync and `org.leave` are gone
 *   with those surfaces (owner #19-#23).
 */

import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import test from 'node:test';
import { openOrganisation } from '../support/browser.mjs';
import { stopChild } from '../support/cli.mjs';
import { ipcCall, startRealDaemon } from '../support/daemon.mjs';
import { OWNER, PYTHON, REPO_ROOT, cleanEnvironment, delay, driverEnabled, recordNotRun, run, waitFor } from '../support/home.mjs';
import { assertNoCredentialLeak, mainArea, manageTabs, openOrgDialog, orgTabNames, orgTabs, withOrgApp } from './org-page.mjs';

async function tabPanel(page, id) {
  await orgTabs(page).locator(`[data-tab-id="${id}"]`).click();
  const panel = page.locator(`[data-org-section="${id}"]`);
  await panel.waitFor();
  return panel;
}

test('org-surfaces: the seeded organisation reads back on every tab, removal and join stay typed failures', { timeout: 420_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('org-surfaces daemon', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  const unique = `surf-${process.pid}-${Date.now()}`;
  const rootSpaceId = randomUUID();
  const org = `group-${rootSpaceId}`;
  const sub = `${unique}-team`;
  const account = `${unique}@example.invalid`;
  const prepare = async (root) => {
    const daemon = await startRealDaemon(root, { registryDouble: true });
    let spaceId;
    try {
      const created = await ipcCall(daemon.socketPath, 'org.create', { name: unique, spaceId: rootSpaceId });
      assert.equal(created.tailnetInitialized, false, 'the isolated daemon starts without a tailnet');
      ({ spaceId } = created);
      await ipcCall(daemon.socketPath, 'orgfs.write', { spaceId, path: 'notes.txt', text: 'notes' });
      await assert.rejects(
        ipcCall(daemon.socketPath, 'orgfs.invite', { spaceId, user: `user:${account}`, mode: 'rw' }),
        /"code":"ORGFS_ORG_SPACE_MEMBERSHIP_VIA_ORG"/,
      );
      await ipcCall(daemon.socketPath, 'org.create', { name: sub, spaceId: randomUUID(), parent: created.org });
      await ipcCall(daemon.socketPath, 'org.use', { org: created.org });
    } finally {
      await stopChild(daemon.child);
    }
    await run(PYTHON, ['-m', 'tests.support.gui_home.org_roster', root, spaceId, account], {
      cwd: REPO_ROOT,
      env: cleanEnvironment(root),
    });
  };
  await withOrgApp({
    prefix: 'mobe-gui-org-surfaces-', mode: 'normal', prepare, daemonOptions: { prepareHome: false, registryDouble: false },
  }, async ({ daemon, gui, app }) => {
    const orgsBefore = (await ipcCall(daemon.socketPath, 'org.list', {})).orgs.map((row) => row.org).sort();
    const { page } = app;
    const main = mainArea(page);

    await openOrganisation(page, 'overview');
    await main.getByRole('heading', { level: 1, name: unique, exact: true }).waitFor();
    assert.equal(await main.getByText(org, { exact: false }).count(), 0);
    assert.deepEqual(await orgTabNames(page), ['概览', '成员', '子组织', '机器', '文件', '邀请']);

    const priorMembers = app.answered('orgfs.members').length;
    const members = await tabPanel(page, 'members');
    await waitFor(async () => app.answered('orgfs.members').length > priorMembers, 'fresh member list', 10_000);
    assert.equal(app.sent('orgfs.members').at(-1).params.spaceId, rootSpaceId);
    const roster = await ipcCall(daemon.socketPath, 'orgfs.members', { spaceId: rootSpaceId });
    assert.equal(roster.members.length, 2);
    assert.deepEqual(app.answered('orgfs.members').at(-1).body.result.members, roster.members);
    await members.getByText(account).waitFor();
    await waitFor(async () => /所有者 · 我/.test(await members.innerText()), 'owner row', 10_000);
    assert.match(await members.innerText(), new RegExp(OWNER));

    const subOrgs = await tabPanel(page, 'sub-orgs');
    await subOrgs.getByText(sub).waitFor();
    assert.match(await subOrgs.innerText(), /负责人/);

    const priorLists = app.answered('org.list').length;
    const priorDirectories = app.answered('org.network').length;
    const machines = await tabPanel(page, 'machines');
    await waitFor(async () => app.answered('org.list').length > priorLists &&
      app.answered('org.network').length > priorDirectories, 'fresh machine directory', 10_000);
    assert.equal(app.sent('org.network').at(-1).params.org, org);
    assert.equal(app.answered('org.network').at(-1).status, 200);
    assert.equal(app.sent('org.use').length, 0);
    await machines.getByText('还没有机器记录。').waitFor();

    const files = await tabPanel(page, 'files');
    await files.getByText(`/${unique}`, { exact: false }).first().waitFor();
    const filesText = await files.innerText();
    assert.match(filesText, /\d+ 份文档/);
    assert.equal(await files.getByRole('button', { name: '新建', exact: true }).count(), 0, 'the files tab is read-only');

    await tabPanel(page, 'members');
    await main.getByRole('button', { name: '编辑组织', exact: true }).click();
    await manageTabs(page).locator('[data-tab-id="roster"]').click();
    await main.getByRole('button', { name: new RegExp(account.replace(/[.]/g, '\\.')) }).click();
    const sheet = main.getByRole('complementary', { name: new RegExp(`^成员 `) });
    await sheet.waitFor();
    await sheet.getByRole('button', { name: '移出组织', exact: true }).click();
    const removeDialog = page.getByRole('dialog', { name: new RegExp(`移出 ${unique}？$`) });
    await removeDialog.waitFor();
    await waitFor(async () => app.answered('org.remove').length === 1, 'org.remove preview answered', 15_000);
    await removeDialog.getByText(/组织网络尚未就绪/).waitFor();
    const removeAnswer = app.answered('org.remove')[0];
    assert.equal(removeAnswer.status, 500);
    assert.equal(removeAnswer.body?.code, 'MEMBERSHIP_NOT_INITIALIZED');
    assert.equal(await removeDialog.getByRole('button', { name: '确认移除', exact: true }).isDisabled(), true);
    await removeDialog.getByRole('button', { name: '取消', exact: true }).click();
    await delay(1_000);
    assert.equal(app.sent('org.remove').length, 1, 'one preview, no retry');
    assert.equal(app.sent('org.remove').some((entry) => entry.params?.confirmed === true), false, 'no confirm sent');

    const link = `https://invite.invalid/not-a-credential-${process.pid}-${Date.now()}`;
    const dialog = await openOrgDialog(page);
    await dialog.getByRole('tab', { name: '用邀请链接加入' }).click();
    await dialog.getByLabel('邀请码或邀请链接').fill(link);
    await dialog.getByRole('button', { name: '核对组织', exact: true }).click();
    await waitFor(async () => app.answered('org.join.preview').length === 1, 'org.join.preview answered', 15_000);
    assert.equal(app.answered('org.join.preview')[0].body.ok, false);
    assert.equal(app.answered('org.join.preview')[0].body.code, 'INVITE_INVALID');
    const refusal = dialog.getByRole('alert');
    await refusal.getByText('无法核对邀请，链接可能无效，也可能是账号或设备与原记录冲突。', { exact: true }).waitFor();
    await refusal.getByText('如果刚换了新链接，请再粘贴一次。否则请核对账号并联系所有者。', { exact: true }).waitFor();
    assert.equal(app.sent('org.join.preview').length, 1, 'one preview, no retry');
    assert.equal(app.sent('org.join.preview')[0].params, null);
    assert.equal(app.sent('org.join.confirm').length + app.sent('org.join').length, 0, 'no join after refusal');
    assert.equal(await page.getByText(/已加入组织/).count(), 0, 'no joined state');
    const orgsAfter = (await ipcCall(daemon.socketPath, 'org.list', {})).orgs.map((row) => row.org).sort();
    assert.deepEqual(orgsAfter, orgsBefore, 'nothing joined');
    await page.keyboard.press('Escape');
    await dialog.waitFor({ state: 'hidden' });
    await openOrganisation(page, 'overview');
    const people = await tabPanel(page, 'members');
    const open = people.getByRole('button', { name: `给 ${account} 发消息`, exact: true });
    const writes = [];
    page.on('request', request => {
      const method = new URL(request.url()).pathname.split('/').at(-1);
      if (method === 'message.send' || method === 'conversations.post') writes.push(method);
    });
    const unavailable = people.getByText('成员身份尚未核验，暂时无法私聊', { exact: true });
    await unavailable.waitFor({ timeout: 10_000 });
    assert.equal(await open.count(), 0);
    assert.equal(await main.locator('textarea:visible').count(), 0);
    const [retry] = await Promise.all([
      page.waitForResponse(response => new URL(response.url()).pathname.endsWith('/orgfs.members')
        && response.request().postDataJSON().spaceId === rootSpaceId),
      people.getByRole('button', { name: '重新读取成员身份', exact: true }).click(),
    ]);
    assert.equal(retry.status(), 200);
    assert.deepEqual((await retry.json()).result.members, roster.members);
    await people.getByRole('button', { name: '重新读取成员身份', exact: true }).waitFor();
    await people.getByText(account, { exact: true }).waitFor();
    await unavailable.waitFor({ timeout: 10_000 });
    assert.equal(await open.count(), 0);
    assert.equal(await main.locator('textarea:visible').count(), 0);
    assert.deepEqual(writes, []);
    await assertNoCredentialLeak(app, [gui.grant, ...gui.secrets, 'not-a-credential']);
    assert.deepEqual(app.errors, []);

    process.stdout.write(`EVIDENCE org-surfaces daemon ${JSON.stringify({
      org,
      filesText,
      remove: { status: removeAnswer.status, code: removeAnswer.body?.code ?? removeAnswer.body?.error?.code ?? null },
      joinPreview: app.answered('org.join.preview'),
    })}\n`);
    process.stdout.write('PASS org-surfaces daemon: tabs read back, removal preview refused without confirm, invalid join refused\n');
  });
});
