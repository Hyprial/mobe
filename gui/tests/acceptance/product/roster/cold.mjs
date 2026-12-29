import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { CONNECTED_READY, OWNER } from '../../support/home.mjs';
import { bar, button, desktop, product } from '../journey.mjs';
import { assertLocked, management, outage, rosterTab } from './session.mjs';

await product('F08.05', async ({ check, block }) => {
  await desktop({ options: { registryDouble: true } }, async session => {
    const { page, ipc } = session;
    const name = '名册首次读取乙组';
    const spaceId = randomUUID();
    const fixture = { spaceId, org: 'group-' + spaceId, accounts: [OWNER], name };
    const outageTest = outage(session, fixture);
    const view = management(page);
    const started = await check('action', async () => {
      await outageTest.start();
      const created = await ipc('org.create', { name, spaceId });
      assert.equal(created.org, fixture.org);
      await ipc('org.use', { org: created.org });
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.locator(CONNECTED_READY).waitFor();
      await button(bar(page), '当前组织，点击切换').click();
      const row = page.locator('.org-switcher__row--current[data-org="' + created.org + '"]');
      await button(row, '管理 ' + name).click();
      await page.getByRole('heading', { name: '管理组织 · ' + name, exact: true }).waitFor();
      await view.waitFor();
      await outageTest.observed();
    });
    if (!started) return;
    await check('outcome', async () => {
      const tab = rosterTab(page);
      if (await tab.isVisible() && await tab.isEnabled() && await tab.getAttribute('aria-selected') !== 'true') {
        await tab.click();
        await view.locator('[data-org-section="roster"]').waitFor();
      }
    });
    await check('outcome', async () => {
      await view.getByText(/(?:名册|成员名单|成员列表).*(?:不可|无法|未能|失败|未确认)|(?:无法|未能|失败).*(?:名册|成员名单|成员列表)/)
        .first().waitFor();
      await button(view, '重新读取').waitFor();
    });
    await check('outcome', async () => {
      assert.equal(await view.locator('[data-org-section="roster"] li, .org-manage__sheet').count(), 0);
      assert.equal(await view.getByText(OWNER, { exact: true }).count(), 0);
    });
    await check('outcome', () => assertLocked(session));
    await outageTest.recover(check, block);
  });
});
