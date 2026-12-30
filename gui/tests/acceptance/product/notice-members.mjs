/** F27.01. The organisation identifier, not its display name, determines the member list. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { product } from './journey.mjs';
import { memberRoster, noticeSurface, oldNoticeEvidence } from './reader-evidence.mjs';
import { newNoticeResult } from './notice-target.mjs';
import { joinedNotices, noticeDesk, row, show, visitMember } from './notices.mjs';

const same = ['同名项目组', '同名项目组'];
const visitor = i => 'visitor-' + i + '@example.invalid';
const members = page => page.locator('[data-org-section="members"]');

async function memberVisible(page, name) {
  const rows = await page.evaluateHandle(noticeSurface, name);
  try {
    return await rows.evaluate(list => list.some(row => row.member));
  } finally {
    await rows.dispose();
  }
}

async function oldTarget(page, event, space, { peer = null, excluded, roster }) {
  if (event.kind !== 'org-member-joined' || event.target.tab !== 'members' || !event.target.org || !space) return null;
  const entry = row(page, event);
  if (await entry.count() !== 1 || !await entry.isVisible()) return null;
  const target = entry.locator('.notifications-row');
  const unique = await target.count() === 1;
  const visible = unique && await target.isVisible();
  if (!visible) return null;
  const control = entry.getByRole('button');
  const count = await control.count();
  const readOnly = count === 0 && await target.evaluate(node =>
    node.matches('div.notifications-row:not(.notifications-row--interactive)') &&
    !node.matches('[role], [tabindex]') && !node.querySelector('button, a, [role="button"], [tabindex]'));
  const disabled = readOnly || (count === 1 && await control.isVisible() && await control.isDisabled());
  const clicked = !disabled && count === 1 && await control.isVisible() && await control.isEnabled();
  const observed = clicked && await newNoticeResult(page, control, { org: event.target.org, space, peer, excluded, roster });
  if (!clicked) await delay(1000);
  console.log('old notice action', { unique, visible, disabled, clicked, observed });
  return oldNoticeEvidence({ unique, visible, disabled, clicked, observed });
}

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
      const evidence = await oldTarget(page, b, orgs[1].space, { excluded: [visitor(0), visitor(1)] });
      const exposed = await Promise.all([0, 1].map(i => memberVisible(page, visitor(i))));
      console.log('deleted target', { evidence, sameNameFallback: exposed[0], deletedContent: exposed[1] });
      assert.deepEqual(exposed, [false, false]);
      if (!evidence) block('recovery', 'Missing evidence for the deleted target notice');
    });
  }, undefined, same);
  await joinedNotices(async ({ page, ipc, fixture: { events: [a, b], org, peers } }, user) => {
    const selected = (await ipc('org.list')).orgs.filter(entry => entry.org === org);
    if (selected.length !== 1 || !selected[0].spaceId) return block('recovery', 'No unique test organization');
    const space = selected[0].spaceId;
    const roster = async () => memberRoster(await ipc('orgfs.members', { spaceId: space }), space);
    const before = await roster();
    if (!before || !peers.every(name => before.includes(name))) return block('recovery', 'Member roster incomplete');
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
      const after = await roster();
      if (after) assert.deepEqual(after, before.filter(name => name !== user));
      else block('recovery', 'Unable to confirm the original space after removal');
      await show(page, b);
      assert.equal(await row(page, a).count(), 1);
      const evidence = await oldTarget(page, b, space, { peer: peers[0], excluded: [user], roster: after });
      const exposed = await memberVisible(page, user);
      const remaining = await memberVisible(page, peers[0]);
      console.log('departed member in target roster', { evidence, exposed, remaining });
      assert.equal(exposed, false);
      if (!evidence || !remaining) block('recovery', 'Original notification action or remaining member unconfirmed');
    });
  });
});
