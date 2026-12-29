/**
 * F27.08 as revised on #3114. Only a successful open of B can read B.
 * A cursor through B would also clear A. Exercise all paths even if the
 * first preview is already wrong.
 */
import assert from 'node:assert/strict';
import { product } from './journey.mjs';
import { badge, joinedNotices, noticeDesk, popup, row, settle, show, visitMember } from './notices.mjs';

await product('F27.08', async ({ check }) => {
  const openOne = async (session, expectedMember) => {
    const { page, fixture: { events: [a, b] } } = session;
    const before = [[b.id, true], [a.id, true]];
    const after = [[b.id, false], [a.id, true]];
    await show(page, b);
    await check('action', async () => {
      assert.deepEqual(await settle(session), before);
      assert.equal(session.count('notifications.seen'), 0);
      await badge(page, 2);
    });
    await check('outcome', async () => {
      await visitMember(page, b);
      await page.locator('[data-org-section="members"]').getByText(expectedMember, { exact: true }).first().waitFor();
      const first = await settle(session);
      await show(page, a);
      const dots = await popup(page).locator('.notifications-row__dot--unseen').count();
      const aUnread = await row(page, a).locator('.notifications-row__dot--unseen').count();
      const reopened = await settle(session);
      await visitMember(page, b);
      const repeated = await settle(session);
      assert.deepEqual(first, after);
      assert.deepEqual(reopened, after);
      assert.deepEqual(repeated, after);
      assert.deepEqual([dots, aUnread], [1, 1]);
      await badge(page, 1);
    });
  };
  await noticeDesk(2, session => openOne(session, 'visitor-1@example.invalid'));
  await noticeDesk(2, async session => {
    const { page, fixture: { events: [a, b] } } = session;
    await check('recovery', async () => {
      await show(page, b);
      await settle(session);
      const failed = [];
      page.on('requestfailed', request => failed.push(new URL(request.url()).pathname.split('/').at(-1)));
      await page.context().setOffline(true);
      try {
        await row(page, b).getByRole('button').click();
        const state = await settle(session);
        const observation = {
          targetReadFailed: failed.some(method => method.startsWith('org')),
          visible: await page.locator('[data-org-section="members"]').getByText('visitor-1@example.invalid').count(),
          writes: session.count('notifications.seen'),
        };
        console.log('offline target', observation);
        assert.deepEqual({ ...observation, state }, {
          targetReadFailed: true, visible: 0, writes: 0, state: [[b.id, true], [a.id, true]],
        });
      } finally {
        await page.context().setOffline(false);
      }
    });
  });
  await joinedNotices(openOne);
});
