import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mainArea, nextResponse, openOrgDialog, sidebarPill } from '../org/org-page.mjs';
import { OWNER, waitFor } from '../support/home.mjs';
import { button, desktop, product } from './journey.mjs';

const original = '原协作空间';
const name = '创建测试组织';
const options = { registryDouble: true };

async function fill(page) {
  const dialog = await openOrgDialog(page);
  await dialog.getByRole('tab', { name: '创建', exact: true }).click();
  await dialog.getByLabel('组织名称').fill(name);
  return dialog;
}

async function switcher(page) {
  await sidebarPill(page).click();
  const menu = page.getByRole('group', { name: '切换组织' });
  await menu.waitFor();
  return menu;
}

await product('F05.01', async ({ check }) => {
  await desktop({
    options,
    seed: ipc => ipc('org.create', { name: original, spaceId: randomUUID() }),
  }, async ({ page, count, ipc, fixture }) => {
    let created;
    if (!await check('action', async () => {
      await sidebarPill(page).filter({ hasText: original }).waitFor();
      const cancelled = await fill(page);
      await button(cancelled, '关闭').click();
      await cancelled.waitFor({ state: 'hidden' });
      assert.equal(count('org.create'), 0);
      assert.deepEqual((await ipc('org.list')).orgs.map(item => item.org), [fixture.org]);
      const dialog = await fill(page);
      const { status, body } = await nextResponse(page, 'org.create', () => button(dialog, '创建组织').click());
      assert.equal(status, 200);
      assert.equal(body?.ok, true);
      created = body.result;
      assert.equal(created.name, name);
      assert.equal(created.existed, false);
      assert.ok(created.spaceId && created.org === 'group-' + created.spaceId);
      assert.notEqual(created.org, fixture.org);
      await dialog.waitFor({ state: 'hidden' });
    })) return;
    await check('outcome', async () => {
      await mainArea(page).getByRole('heading', { level: 1, name, exact: true }).waitFor();
      const current = (await switcher(page)).locator('[data-org="' + created.org + '"]');
      assert.equal(await button(current, name).getAttribute('aria-current'), 'true');
      await button(current, '管理 ' + name).click();
      await page.getByRole('tab', { name: '成员名册', exact: true }).click();
      await page.locator('[data-org-section="roster"]').getByText(/所有者/).first().waitFor();
      const listed = (await ipc('org.list')).orgs;
      assert.equal(listed.filter(row => row.org === created.org && row.role === 'owner').length, 1);
      const roster = await ipc('orgfs.members', { spaceId: created.spaceId });
      assert.ok(roster.members.some(member => member.user === 'user:' + OWNER));
      await page.locator('[data-mobe-card="true"]').click();
      const chat = page.locator('.app-frame[data-shell-page="chat"]');
      await chat.waitFor();
      await sidebarPill(page).filter({ hasText: name }).waitFor();
      const before = (await switcher(page)).locator('[data-org="' + fixture.org + '"]');
      await button(before, original).click();
      await sidebarPill(page).filter({ hasText: original }).waitFor();
      assert.ok(await chat.isVisible());
      assert.equal(count('org.create'), 1);
    });
  });
  let requests;
  let droppedAt;
  await desktop({ options: {
    ...options, throughProxy: true, dropMethod: 'org.create', onDrop: () => { droppedAt = requests.length; },
  } },
    async ({ page, ipc, proxy, count }) => {
      requests = proxy.posts;
      await check('recovery', async () => {
        const dialog = await fill(page);
        await button(dialog, '创建组织').click();
        await dialog.getByText(/结果未知.*未自动重试/).waitFor();
        await waitFor(() => proxy.dropped.length === 1, 'one lost create response');
        const writes = proxy.posts.filter(record => record.method === 'org.create');
        assert.equal(writes.length, 1);
        const target = writes[0].params.spaceId;
        assert.ok(target);
        assert.ok(droppedAt > proxy.posts.indexOf(writes[0]));
        assert.ok(proxy.posts.slice(droppedAt).some(record => record.method === 'org.list'));
        const matching = (await ipc('org.list')).orgs.filter(row => row.name === name);
        assert.deepEqual(matching.map(row => row.spaceId), [target]);
        await page.keyboard.press('Escape');
        await dialog.waitFor({ state: 'hidden' });
        const row = (await switcher(page)).locator('[data-org="' + matching[0].org + '"]');
        await button(row, name).waitFor();
        assert.equal(count('org.create'), 1);
        assert.equal(proxy.posts.filter(record => record.method === 'org.create').length, 1);
      });
    });
});
