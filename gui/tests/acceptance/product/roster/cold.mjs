import assert from 'node:assert/strict';
import { CONNECTED_READY } from '../../support/home.mjs';
import { bar, button, product } from '../journey.mjs';
import { withRoster } from './fixture.mjs';
import { assertLocked, management, outage, rosterTab } from './session.mjs';

await product('F08.05', async ({ check, block }) => {
  await withRoster(true, async session => {
    const { page, fixture, initialRoute } = session;
    const outageTest = outage(session, fixture);
    const view = management(page);
    const started = await check('action', async () => {
      await outageTest.start();
      await page.unroute(initialRoute);
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.locator(CONNECTED_READY).waitFor();
      await button(bar(page), '当前组织，点击切换').click();
      const row = page.locator('.org-switcher__row--current[data-org="' + fixture.org + '"]');
      await button(row, '管理 ' + fixture.name).click();
      await page.getByRole('heading', { name: '管理组织 · ' + fixture.name, exact: true }).waitFor();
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
      for (const account of fixture.accounts) assert.equal(await view.getByText(account, { exact: true }).count(), 0);
    });
    await check('outcome', () => assertLocked(session));
    await outageTest.recover(check, block);
  });
});
