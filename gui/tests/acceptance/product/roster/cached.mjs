import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { openOrganisation } from '../../support/browser.mjs';
import { cleanEnvironment, OWNER, PYTHON, REPO_ROOT, run } from '../../support/home.mjs';
import { button, daemonVisit, desktop, product } from '../journey.mjs';
import { assertLocked, management, outage, rosterTab, verifySource, visibleRoster } from './session.mjs';

async function prepare(root) {
  const name = '名册重读甲组';
  const peer = 'roster-' + randomUUID() + '@example.invalid';
  const { org, spaceId } = await daemonVisit(root, { registryDouble: true }, async ipc => {
    const created = await ipc('org.create', { name, spaceId: randomUUID() });
    await ipc('org.use', { org: created.org });
    return created;
  });
  await run(PYTHON, ['-m', 'tests.support.gui_home.org_roster', root, spaceId, peer], {
    cwd: REPO_ROOT, env: cleanEnvironment(root), timeout: 60_000,
  });
  return { name, org, spaceId, accounts: [OWNER, peer] };
}

await product('F08.04', async ({ check, block }) => {
  await desktop({ prepare }, async session => {
    const { page, ipc, fixture } = session;
    const outageTest = outage(session, fixture);
    const view = management(page);
    const started = await check('action', async () => {
      await verifySource(ipc, fixture);
      await outageTest.read(() => openOrganisation(page, 'members'));
      const members = page.locator('[data-page="org"] [data-org-section="members"]');
      await page.getByRole('heading', { name: fixture.name, exact: true }).waitFor();
      await visibleRoster(members, fixture.accounts);
      assert.equal(await members.getByText(/管理设备|管理端在线|设备在线|旧名单|旧名册|只读/).count(), 0);
      await button(members, '编辑组织').click();
      await view.locator('[data-org-section="basics"]').waitFor();
      await outageTest.start();
      await rosterTab(page).click();
      await outageTest.observed();
    });
    if (!started) return;
    await check('outcome', async () => {
      await view.getByText(/旧名单|旧名册|上次.*(?:名单|名册)|最后一次.*(?:名单|名册)/).first().waitFor();
      await view.getByText(/只读|仅可查看|只能查看|仅供查看/).first().waitFor();
      const panel = view.locator('[data-org-section="roster"]');
      await visibleRoster(panel, fixture.accounts);
      const row = panel.getByRole('button').filter({ hasText: fixture.accounts[1] });
      if (await row.isVisible() && await row.isEnabled()) {
        await row.click();
        await view.getByRole('complementary', { name: '成员 ' + fixture.accounts[1], exact: true }).waitFor();
      }
      await button(view, '重新读取').waitFor();
    });
    await check('outcome', () => assertLocked(session));
    await outageTest.recover(check, block);
  });
});
