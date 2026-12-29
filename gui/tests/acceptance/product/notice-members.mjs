/** F27.01. The organisation identifier, not its display name, determines the member list. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { product } from './journey.mjs';
import { noticeDesk, row, show, visitMember } from './notices.mjs';

const same = ['同名项目组', '同名项目组'];
const visitor = i => 'visitor-' + i + '@example.invalid';
const members = page => page.locator('[data-org-section="members"]');

await product('F27.01', async ({ check, block }) => {
  await noticeDesk(2, async ({ page, fixture: { events, orgs } }) => {
    await check('action', async () => {
      assert.notEqual(orgs[0].org, orgs[1].org);
      await show(page, events[1]);
      for (const i of [0, 1]) {
        const item = events[i];
        assert.equal(item.target.tab, 'members');
        assert.ok((await row(page, item).innerText()).includes(visitor(i)));
        assert.equal(await row(page, item).getByRole('button').count(), 1);
      }
    });
    await check('outcome', async () => {
      for (const i of [1, 0]) {
        if (i === 0) await show(page, events[0]);
        await visitMember(page, events[i]);
        await members(page).getByText(visitor(i), { exact: true }).first().waitFor();
        assert.equal(await members(page).getByText(visitor(1 - i), { exact: true }).count(), 0);
        await page.getByRole('heading', { name: same[i], exact: true }).first().waitFor();
      }
    });
  }, undefined, same);
  await noticeDesk(2, async ({ page, ipc, fixture: { events: [, b], orgs } }) => {
    const org = orgs[1].org;
    const preview = await ipc('org.delete', { org });
    const outcome = await ipc('org.delete', { org, confirmed: true, operationId: preview.operationId });
    assert.equal(outcome.phase, 'complete');
    assert.ok(!(await ipc('org.list')).orgs.some(entry => entry.org === org));
    await check('recovery', async () => {
      await show(page, (await ipc('notifications.list')).items[0]);
      const target = row(page, b).getByRole('button');
      if (await target.count() && await target.isEnabled()) await target.click();
      await delay(1000);
      const exposed = await Promise.all([0, 1].map(i => members(page).getByText(visitor(i), { exact: true }).first().isVisible()));
      console.log('deleted target', { sameNameFallback: exposed[0], deletedContent: exposed[1] });
      assert.deepEqual(exposed, [false, false]);
    });
    block('recovery', 'Deleted target checked separately. Revoking only the viewer requires a second authority.');
  }, undefined, same);
});
