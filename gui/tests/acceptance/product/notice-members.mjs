/** F27.01. The organisation identifier, not its display name, determines the member list. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { product } from './journey.mjs';
import { joinedNotices, noticeDesk, row, show, visitMember } from './notices.mjs';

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
      const opened = [];
      assert.notEqual(events[0].id, events[1].id);
      for (const i of [1, 0, 1]) {
        if (opened.length) await show(page, events[i]);
        const target = row(page, events[i]);
        assert.equal(await target.count(), 1);
        assert.ok(await target.isVisible());
        opened.push(await target.getAttribute('data-notification-id'));
        await visitMember(page, events[i]);
        await members(page).getByText(visitor(i), { exact: true }).first().waitFor();
        assert.equal(await members(page).getByText(visitor(1 - i), { exact: true }).count(), 0);
        await page.getByRole('heading', { name: same[i], exact: true }).first().waitFor();
      }
      assert.deepEqual(opened, [events[1].id, events[0].id, events[1].id]);
      console.log('reopened original notification after visiting the other organization');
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
  }, undefined, same);
  await joinedNotices(async ({ page, ipc, fixture: { events: [a, b], org, peers } }, user) => {
    const selected = (await ipc('org.list')).orgs.filter(entry => entry.org === org);
    if (selected.length !== 1 || !selected[0].spaceId) return block('recovery', 'No unique test organization');
    const roster = async () => {
      const result = await ipc('orgfs.members', { spaceId: selected[0].spaceId });
      if (result.identityError) throw new Error('Unable to check member identity');
      return result.members.map(m => m.user.replace(/^user:/, '')).sort();
    };
    const before = await roster();
    if (!peers.every(name => before.includes(name))) return block('recovery', 'Member roster incomplete');
    const opened = await check('outcome', async () => {
      await show(page, a);
      await visitMember(page, a);
      for (const peer of peers) {
        await members(page).getByText(peer, { exact: true }).first().waitFor();
      }
    });
    if (!opened) return block('recovery', 'Original member roster unavailable');
    const params = { org, user };
    const preview = await ipc('org.remove', params);
    if (preview.phase !== 'pending-confirmation' || !preview.operationId || preview.deviceIds?.length !== 1) {
      return block('recovery', 'Member removal not ready');
    }
    const result = await ipc('org.remove', {
      ...params, confirmed: true, operationId: preview.operationId, deviceIds: preview.deviceIds,
    });
    if (result.phase !== 'complete') return block('recovery', 'Target member removal not complete');
    await check('recovery', async () => {
      assert.deepEqual(await roster(), before.filter(name => name !== user));
      await show(page, b);
      assert.equal(await row(page, a).count(), 1);
      const target = row(page, b).getByRole('button');
      if (await target.isVisible() && await target.isEnabled()) await target.click();
      await delay(1000);
      const exposed = await members(page).getByText(user, { exact: true }).first().isVisible();
      console.log('departed member in target roster', exposed);
      assert.equal(exposed, false);
    });
  });
});
