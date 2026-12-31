import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { sidebarPill } from '../org/org-page.mjs';
import { button, desktop, product } from './journey.mjs';

const name = '同名删除测试组';

async function openMenu(page) {
  await sidebarPill(page).filter({ hasText: name }).click();
  const menu = page.getByRole('group', { name: '切换组织' });
  await menu.waitFor();
  return menu;
}

const row = (menu, id) => menu.locator('[data-org="' + id + '"]');

async function deleteRequest(page, click) {
  const [response] = await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname === '/daemon/request/org.delete'),
    click(),
  ]);
  assert.equal(response.status(), 200);
  const body = await response.json();
  assert.equal(body.ok, true);
  return { params: response.request().postDataJSON(), result: body.result };
}

async function preview(page, org) {
  const danger = page.getByRole('region', { name: '危险操作' });
  const { params, result } = await deleteRequest(page, () => button(danger, '删除组织').click());
  assert.deepEqual(params, { org });
  assert.equal(result.phase, 'pending-confirmation');
  assert.ok(result.operationId);
  const dialog = page.getByRole('dialog', { name: '删除组织 ' + name, exact: true });
  await dialog.getByText('其他受影响的设备', { exact: true }).waitFor();
  await dialog.getByText(/删除后不能恢复/).first().waitFor();
  const confirm = button(dialog, '确认删除');
  const field = dialog.getByLabel('输入组织名确认');
  await field.fill(name + '错误');
  assert.ok(await confirm.isDisabled());
  await field.fill(name);
  assert.ok(await confirm.isEnabled());
  return { dialog, confirm, operationId: result.operationId };
}

await product('F05.04', async ({ check }) => {
  await desktop({
    options: { registryDouble: true, throughProxy: true, dropMethod: 'org.delete' },
    seed: async ipc => {
      const create = () => ipc('org.create', { name, spaceId: randomUUID() });
      return [await create(), await create()];
    },
  }, async ({ page, fixture, count, ipc, proxy }) => {
    const [{ org, spaceId }, { org: kept }] = fixture;
    const listed = async () => (await ipc('org.list')).orgs.map(item => item.org).sort();
    const members = async () => (await ipc('orgfs.members', { spaceId })).members.map(m => m.user).sort();
    if (!await check('action', async () => {
      assert.ok(org && kept && org !== kept);
      const before = await members();
      assert.ok(before.length);
      assert.deepEqual(await listed(), [org, kept].sort());
      const menu = await openMenu(page);
      await button(row(menu, kept), '管理 ' + name).waitFor();
      await button(row(menu, org), '管理 ' + name).click();
      await page.getByRole('tab', { name: '基础信息', exact: true }).click();
      await button(page.getByRole('region', { name: '危险操作' }), '删除组织').click();
      const interrupted = page.getByRole('dialog', { name: '删除组织 ' + name, exact: true });
      await interrupted.getByRole('alert').waitFor();
      assert.ok(await button(interrupted, '确认删除').isDisabled());
      assert.equal(proxy.dropped.length, 1);
      assert.deepEqual(proxy.dropped[0].request.params, { org });
      assert.equal(proxy.dropped[0].response.result.phase, 'pending-confirmation');
      await button(interrupted, '取消').click();
      await interrupted.waitFor({ state: 'hidden' });
      assert.equal(count('org.delete'), 1);
      assert.deepEqual(await listed(), [org, kept].sort());
      const { dialog } = await preview(page, org);
      await button(dialog, '取消').click();
      await dialog.waitFor({ state: 'hidden' });
      assert.equal(count('org.delete'), 2);
      assert.deepEqual(await listed(), [org, kept].sort());
      assert.deepEqual(await members(), before);
    })) return;
    if (!await check('outcome', async () => {
      const { confirm, dialog, operationId } = await preview(page, org);
      const { params, result } = await deleteRequest(page, () => confirm.click());
      assert.deepEqual(params, { org, confirmed: true, operationId });
      assert.equal(result.phase, 'complete');
      await dialog.waitFor({ state: 'hidden' });
      assert.equal(count('org.delete'), 4);
      assert.deepEqual(await listed(), [kept]);
      const menu = await openMenu(page);
      await row(menu, kept).waitFor();
      assert.equal(await row(menu, org).count(), 0);
      await button(row(menu, kept), name).click();
    })) return;
    await check('recovery', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      const menu = await openMenu(page);
      assert.equal(await row(menu, org).count(), 0);
      await button(row(menu, kept), '管理 ' + name).click();
      await page.getByRole('tab', { name: '成员名册', exact: true }).click();
      await page.locator('[data-org-section="roster"]').getByText(/所有者/).first().waitFor();
      assert.deepEqual(await listed(), [kept]);
      assert.equal(count('org.delete'), 4);
    });
  });
});
