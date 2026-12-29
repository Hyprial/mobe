import assert from 'node:assert/strict';
import { join } from 'node:path';
import { sidebarPill } from '../../org/org-page.mjs';
import { launchBrowser } from '../../support/browser.mjs';
import { ipcCall } from '../../support/daemon.mjs';
import { CONNECTED_READY } from '../../support/home.mjs';
import { button, inBrowser, product } from '../journey.mjs';
import { assertNoWrites } from '../roster/observations.mjs';
import { assertAccess, assertPreview, denied, validateLab } from './membership.mjs';

const socket = actor => join(actor.root, 'state', 'daemon.sock');
const read = (actor, method, params = {}) => ipcCall(socket(actor), method, params);
const change = /编辑组织|邀请成员|新增成员|添加成员|移出组织|移除成员|变更归属|更换归属|确认移除|确认添加/;

async function snapshot(lab) {
  const result = [];
  for (const actor of lab.peers) {
    const login = await read(actor, 'onboarding.status');
    const { orgs } = await read(actor, 'org.list');
    const { self } = await read(actor, 'org.network', { org: lab.org });
    const { spaces } = await read(actor, 'orgfs.spaces');
    const roster = await read(actor, 'orgfs.members', { spaceId: lab.spaceId });
    result.push(assertAccess(lab, actor, { login, orgs, self, spaces, roster }));
  }
  assert.equal(new Set(result.map(row => row.name)).size, 1);
  return result;
}

async function menu(page, lab, actor) {
  await sidebarPill(page).filter({ hasText: lab.name }).click();
  const picker = page.getByRole('group', { name: '切换组织', exact: true });
  const row = picker.locator('li[data-org="' + lab.org + '"]');
  const current = row.locator('button[aria-current="true"]');
  await current.waitFor();
  assert.equal(await picker.locator('button[aria-current="true"]').count(), 1);
  assert.equal(await current.getAttribute('aria-label'), lab.name);
  await current.getByText(actor.role === 'owner' ? /^所有者/ : /^成员/).waitFor();
  return row;
}

async function people(panel, lab, actor) {
  const rows = panel.getByRole('listitem');
  for (const peer of lab.peers) {
    const row = rows.filter({ has: panel.page().getByText(peer.account, { exact: true }) });
    const role = peer.role === 'owner' ? '所有者' : '成员';
    await row.getByText(role + (peer === actor ? ' · 我' : ''), { exact: true }).waitFor();
  }
  assert.equal(await rows.count(), lab.peers.length);
}

async function manage({ page, methods }, lab) {
  const [owner, , target] = lab.peers;
  const row = await menu(page, lab, owner);
  const manage = button(row, '管理 ' + lab.name);
  assert.equal((await manage.innerText()).trim(), '管理');
  await manage.click();
  await page.getByRole('heading', { name: '管理组织 · ' + lab.name, exact: true }).waitFor();
  const view = page.locator('[data-page="org-manage"]');
  await view.getByRole('tab', { name: '成员名册', exact: true }).click();
  const panel = view.locator('[data-org-section="roster"]');
  await people(panel, lab, owner);
  assert.ok(await button(panel, '邀请成员').isEnabled());
  await panel.getByRole('button').filter({ hasText: target.account }).click();
  const sheet = view.getByRole('complementary', { name: '成员 ' + target.account, exact: true });
  const url = new URL('/daemon/request/org.remove', page.url()).href;
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url() === url && r.request().method() === 'POST'),
    button(sheet, '移出组织').click(),
  ]);
  assert.equal(response.status(), 200);
  const body = await response.json();
  assert.ok(body.ok);
  assertPreview(lab, target, response.request().postDataJSON(), body.result);
  const dialog = page.getByRole('dialog', { name: '把 ' + target.account + ' 移出 ' + lab.name + '？', exact: true });
  await dialog.waitFor();
  assert.ok(await button(dialog, '确认移除').isDisabled());
  await button(dialog, '取消').click();
  await dialog.waitFor({ state: 'hidden' });
  await sheet.waitFor();
  await people(panel, lab, owner);
  assert.equal(methods.filter(method => method === 'org.remove').length, 1);
  assertNoWrites(methods.filter(method => method !== 'org.remove'));
  console.log('F08.01 owner opened and cancelled one authorized preview');
}

async function inspect({ page, methods }, lab, check, initial) {
  const member = lab.peers[1];
  const row = await menu(page, lab, member);
  assert.equal(await button(row, '管理 ' + lab.name).count(), 0);
  const view = row.getByRole('button', { name: /^查看(?:$|[ ·])/ });
  const visible = await view.isVisible();
  if (initial) {
    console.log('F08.01 member view label', visible);
    await check('outcome', () => assert.ok(visible));
  }
  await (visible ? view : button(row, '组织名册 · ' + lab.name)).click();
  await page.getByRole('heading', { name: lab.name, exact: true }).waitFor();
  const panel = page.locator('[data-page="org"] [data-org-section="members"]');
  await people(panel, lab, member);
  assert.equal(await page.getByRole('button', { name: change }).count(), 0);
  assert.equal(await page.getByRole('dialog').count(), 0);
  assert.equal(await page.locator('[data-page="org-manage"]').count(), 0);
  assertNoWrites(methods);
  console.log('F08.01 member roster read only', { reopened: !initial });
}

async function refused(lab) {
  const [, member, target] = lab.peers;
  const ownRoster = await read(member, 'orgfs.members', { spaceId: lab.spaceId });
  assert.ok(!ownRoster.identityError);
  const rows = ownRoster.members.filter(row => row.space_id === lab.spaceId && row.user === 'user:' + target.account);
  assert.equal(rows.length, 1);
  await assert.rejects(read(member, 'org.remove', { org: lab.org, user: rows[0].user }), denied);
  console.log('F08.01 ordinary account preview refused by role');
}

await product('F08.01', async ({ check }) => {
  assert.equal(process.env.MOBE_NETWORK_ISOLATED, '1');
  const chunks = [];
  for await (const data of process.stdin) chunks.push(data);
  const lab = JSON.parse(Buffer.concat(chunks).toString());
  validateLab(lab);
  const [owner, member] = lab.peers;
  const before = await snapshot(lab);
  lab.name = before[0].name;
  const unchanged = async () => assert.deepEqual(await snapshot(lab), before);
  console.log('F08.01 verified owner, member and third participant');
  const browser = await launchBrowser();
  const visit = (actor, exercise) => inBrowser({ browser, root: actor.root, socket: socket(actor), visit: exercise });
  try {
    await visit(member, async session => {
      await visit(owner, async ownerSession => {
        await check('action', () => manage(ownerSession, lab));
      });
      await check('action', unchanged);
      await check('outcome', () => inspect(session, lab, check, true));
      await check('recovery', () => refused(lab));
      await check('recovery', async () => {
        await session.page.reload({ waitUntil: 'domcontentloaded' });
        await session.page.locator(CONNECTED_READY).waitFor();
        await inspect(session, lab, check, false);
      });
      await check('recovery', unchanged);
    });
  } finally {
    await browser.close();
  }
}).catch(error => {
  const frame = error.stack?.match(/(?:membership|verify)\.mjs:\d+:\d+/)?.[0];
  console.error('F08.01 runner', error.name, frame);
  process.exitCode = 2;
});
