/** F27.01. The organisation identifier, not its display name, determines the member list. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { product } from './journey.mjs';
import { oldNoticeEvidence, freshNoticeResult, noticeRead, observeClick } from './reader-evidence.mjs';
import { joinedNotices, noticeDesk, popup, row, show, visitMember } from './notices.mjs';

const same = ['同名项目组', '同名项目组'];
const visitor = i => 'visitor-' + i + '@example.invalid';
const members = page => page.locator('[data-org-section="members"]');

function noticeResults(page, peer) {
  return page.evaluateHandle(expected => [...document.querySelectorAll(
    '[data-page="org"] [data-org-section="members"], [role="alert"], [data-page="org"]'
  )].filter(node => node.checkVisibility({ opacityProperty: true, visibilityProperty: true }))
    .map(node => {
      const text = node.innerText.trim();
      const member = node.matches('[data-org-section="members"]') && Boolean(expected) &&
        [...node.querySelectorAll('*')].some(child => child.innerText?.trim() === expected &&
          child.checkVisibility({ opacityProperty: true, visibilityProperty: true }));
      const refused = !expected && (node.matches('[role="alert"]')
        ? text === '暂时无法打开成员名册，请检查网络和组织访问权限。'
        : node.matches('[data-page="org"]') && text.split('\n').includes('这个组织不在你的组织列表里'));
      return { node, text, member, refused };
    }), peer);
}

async function newNoticeResult(page, control, target) {
  const before = await noticeResults(page, target.peer);
  const origin = new URL(page.url()).origin;
  let proof = null;
  let clicked = false;
  function observe(request) {
    const url = new URL(request.url());
    if (!clicked || request.method() !== 'POST' || url.origin !== origin || request.frame() !== page.mainFrame()) return;
    const method = url.pathname.split('/').at(-1);
    if (method !== 'orgfs.members' && method !== 'org.list') return;
    request.response().then(async response => {
      if (!response?.ok()) return;
      const result = noticeRead(target, method, request.postDataJSON(), await response.json());
      if (result) proof = result;
    }).catch(() => {});
  }
  page.on('request', observe);
  try {
    await observeClick(page, control, () => { clicked = true; });
    const deadline = Date.now() + 4500;
    while (Date.now() < deadline) {
      await delay(150);
      if (!proof || (proof === 'member' && await popup(page).isVisible())) continue;
      const after = await noticeResults(page, target.peer);
      try {
        if (await page.evaluate(freshNoticeResult, [before, after, proof])) return true;
      } finally {
        await after.dispose();
      }
    }
    return false;
  } finally {
    page.off('request', observe);
    await before.dispose();
  }
}

async function oldTarget(page, event, space, peer = null) {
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
  const observed = clicked && await newNoticeResult(page, control, { org: event.target.org, space, peer });
  await delay(1000);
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
      const evidence = await oldTarget(page, b, orgs[1].space);
      const exposed = await Promise.all([0, 1].map(i => members(page).getByText(visitor(i), { exact: true }).first().isVisible()));
      console.log('deleted target', { evidence, sameNameFallback: exposed[0], deletedContent: exposed[1] });
      assert.deepEqual(exposed, [false, false]);
      if (!evidence) block('recovery', 'Missing evidence for the deleted target notice');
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
      const evidence = await oldTarget(page, b, selected[0].spaceId, peers[0]);
      const exposed = await members(page).getByText(user, { exact: true }).first().isVisible();
      const remaining = await members(page).getByText(peers[0], { exact: true }).first().isVisible();
      console.log('departed member in target roster', { evidence, exposed, remaining });
      assert.equal(exposed, false);
      if (!evidence || !remaining) block('recovery', 'Original notification action or remaining member unconfirmed');
    });
  });
});
