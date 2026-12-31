/**
 * Exercise local admission and two actual joins from isolated member daemons.
 * No insert into a notification database or synthetic UI response.
 */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { once } from 'node:events';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { launchBrowser } from '../support/browser.mjs';
import { ipcCall } from '../support/daemon.mjs';
import { cleanEnvironment, delay, PYTHON, REPO_ROOT, run, waitFor } from '../support/home.mjs';
import { bar, button, daemonVisit, desktop, inBrowser } from './journey.mjs';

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

export async function joinedNotices(visit) {
  const driver = join(REPO_ROOT, 'contract/e2e/product/_local_members.py');
  const child = spawn(PYTHON, [driver], { stdio: ['pipe', 'pipe', 'inherit'], cwd: REPO_ROOT });
  const finished = once(child, 'exit');
  const lines = createInterface({ input: child.stdout });
  try {
    const line = await lines[Symbol.asyncIterator]().next();
    if (line.done) throw new Error('Isolated group membership prerequisite unavailable');
    const { root, org, peers, peerRoots } = JSON.parse(line.value);
    const browser = await launchBrowser();
    try {
      await inBrowser({
        root, browser, socket: join(root, 'state', 'daemon.sock'),
        visit: async session => {
          const events = (await list(session.ipc)).reverse();
          assert.equal(events.length, 2);
          assert.equal(new Set(peers).size, 2);
          assert.notEqual(events[0].id, events[1].id);
          assert.ok(events[0].seq < events[1].seq);
          for (const [index, event] of events.entries()) {
            assert.equal(event.kind, 'org-member-joined');
            assert.equal(event.target.org, org);
            assert.equal(event.target.tab, 'members');
            assert.ok(event.unseen && event.text.includes(peers[index]));
          }
          assert.equal(await status(session.ipc), 2);
          await badge(session.page, 2);
          console.log('verified two independent member joins in one organisation');
          assert.equal(new Set([root, ...peerRoots]).size, 3);
          const clients = peerRoots.map(dir => (method, params = {}) =>
            ipcCall(join(dir, 'state', 'daemon.sock'), method, params));
          return visit({ ...session, fixture: { events, org, clients, peers } }, peers[1]);
        },
      });
    } finally {
      await browser.close();
    }
  } finally {
    lines.close();
    child.stdin.end();
    const [code] = await finished;
    if (code !== 0) throw new Error('Isolated membership scenario did not complete');
  }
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
