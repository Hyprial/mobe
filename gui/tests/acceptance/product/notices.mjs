/**
 * The account registry and the remote identities are controlled. On the
 * owner, local admission writes the real membership and emits the notice.
 * No insert into a notification database or synthetic UI response.
 */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { cleanEnvironment, delay, PYTHON, REPO_ROOT, run, waitFor } from '../support/home.mjs';
import { bar, button, daemonVisit, desktop } from './journey.mjs';

export const bell = page => button(bar(page), /^通知/);
export const popup = page => page.locator('.notifications-popover');
export const row = (page, item) => page.locator('[data-notification-id="' + item.id + '"]');
export const status = async ipc => (await ipc('notifications.status')).unseenCount;
export const list = async ipc => (await ipc('notifications.list', { limit: 50 })).items;

export async function admit(root, spaces) {
  const env = cleanEnvironment(root);
  delete env.MOBE_USER_ID;
  await run(PYTHON, ['-m', 'tests.support.gui_home.join_notices', root, ...spaces], {
    cwd: REPO_ROOT, env, timeout: 60_000,
  });
}

export async function prepareNotices(root, count = 2, names = ['甲组通知', '乙组通知']) {
  const orgs = await daemonVisit(root, { registryDouble: true }, async ipc => {
    const result = [];
    for (const name of names) {
      const item = await ipc('org.create', { name, spaceId: randomUUID() });
      result.push({ org: item.org, name, space: item.spaceId });
    }
    await ipc('org.use', { org: result[0].org });
    assert.equal(await status(ipc), 0);
    return result;
  });
  if (count) await admit(root, Array.from({ length: count }, (_, i) => orgs[i % 2].space));
  return orgs;
}

export async function noticeDesk(size, visit, seed, names) {
  return desktop({
    prepare: root => prepareNotices(root, size, names),
    options: { env: { MOBE_USER_ID: undefined, ...(seed ? { MOBE_SENDER_AUTH_MODE: 'observe' } : {}) } },
    seed: async (ipc, orgs) => {
      const events = (await list(ipc)).reverse();
      assert.equal(await status(ipc), size);
      assert.equal(events.length, size);
      for (const [index, item] of events.entries()) {
        assert.equal(item.kind, 'org-member-joined');
        assert.equal(item.target.org, orgs[index % 2].org);
        assert.ok(item.unseen && item.text.includes('visitor-' + index + '@example.invalid'));
        assert.ok(!index || events[index - 1].seq < item.seq);
      }
      return { events, orgs, data: await seed?.(ipc) };
    },
  }, async session => {
    await badge(session.page, size);
    return visit(session);
  });
}

export async function badge(page, count) {
  const expected = count ? '通知，' + count + ' 条未读' : '通知';
  await waitFor(async () => await bell(page).getAttribute('aria-label') === expected, 'bell count', 7000);
}

export async function show(page, item) {
  await bell(page).click();
  await popup(page).waitFor();
  if (item) await row(page, item).waitFor();
  else await popup(page).getByText('暂无通知', { exact: true }).waitFor();
}

export async function dismiss(page) {
  await page.mouse.click(1150, 700);
  await popup(page).waitFor({ state: 'hidden' });
}

export async function snapshot(ipc) {
  const items = await list(ipc);
  const count = await status(ipc);
  assert.equal(items.filter(item => item.unseen).length, count);
  return items.map(item => [item.id, item.unseen]);
}

export async function settle(session) {
  await delay(500);
  const items = await snapshot(session.ipc);
  console.log('notification observations', {
    count: items.filter(([, unread]) => unread).length,
    writes: session.count('notifications.seen'),
  });
  return items;
}

export async function visitMember(page, item) {
  await row(page, item).getByRole('button').click();
  await popup(page).waitFor({ state: 'hidden' });
  await page.locator('[data-org-section="members"]').waitFor();
}
