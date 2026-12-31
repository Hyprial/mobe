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
import { operator } from './reader-identity.mjs';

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

async function localMembers(visit) {
  assert.equal(process.env.MOBE_NETWORK_ISOLATED, '1');
  const driver = join(REPO_ROOT, 'contract/e2e/product/_local_members.py');
  const child = spawn(PYTHON, [driver], { stdio: ['pipe', 'pipe', 'pipe'], cwd: REPO_ROOT });
  const finished = once(child, 'close');
  const diagnostics = createInterface({ input: child.stderr });
  let assertion = false;
  diagnostics.on('line', line => {
    if (/^AssertionError(?::|$)/u.test(line)) assertion = true;
    if (/^(?:__main__\.)?Unavailable(?::|$)/u.test(line)) assertion = false;
  });
  let interrupted;
  const lines = createInterface({ input: child.stdout });
  try {
    const line = await lines[Symbol.asyncIterator]().next();
    if (line.done) {
      await finished;
      assert.ok(!assertion, 'Isolated group membership check failed');
      throw new Error('Isolated group membership prerequisite unavailable');
    }
    const browser = await launchBrowser();
    try {
      return await visit({ ...JSON.parse(line.value), browser });
    } finally {
      await browser.close();
    }
  } catch (error) {
    interrupted = error;
    throw error;
  } finally {
    lines.close();
    child.stdin.end();
    const [code] = await finished;
    diagnostics.close();
    if (code !== 0 && !interrupted) {
      assert.ok(!assertion, 'Isolated group membership cleanup failed');
      throw new Error('Isolated membership scenario did not complete');
    }
  }
}

export async function joinedAccounts(recorder, exercise) {
  return runMemberSteps(recorder, steps => localMembers(async ({ root, peerRoots, org, peers, browser }) => {
    assert.equal(new Set([root, ...peerRoots]).size, 3);
    const actors = await Promise.all([root, ...peerRoots].map(operator));
    const [a, b, c] = actors;
    assert.equal(new Set(actors.map(user => user.from)).size, 3);
    assert.deepEqual([b.from, c.from], peers.map(name => 'user:' + name));
    for (const actor of actors) {
      assert.equal((await actor.ipc('org.use', { org })).current, org);
      const selected = (await actor.ipc('org.list')).orgs.filter(row => row.current);
      assert.equal(selected.length, 1);
      assert.equal(selected[0].org, org);
      const { spaceId } = selected[0];
      assert.equal('group-' + spaceId, org);
      const { members } = await actor.ipc('orgfs.members', { spaceId });
      for (const user of actors) {
        const matches = members.filter(m => m.user === user.from);
        assert.equal(matches.length, 1);
        assert.equal(matches[0].space_id, spaceId);
        assert.match(matches[0].uidRef, /^u\..+/);
        assert.equal(members.filter(m => m.uidRef === matches[0].uidRef).length, 1);
        const address = 'user:' + matches[0].uidRef;
        if (user.address) assert.equal(user.address, address);
        user.address = address;
      }
    }
    assert.equal(new Set(actors.map(user => user.address)).size, 3);
    await exercise({ a, b, c, browser, org }, steps);
  }));
}

function checked(inspect) {
  return async () => {
    try {
      return await inspect();
    } catch (error) {
      if (error.message?.includes('strict mode violation')) assert.fail('Ambiguous interface target');
      throw error;
    }
  };
}

export async function runMemberSteps(steps, exercise) {
  try {
    await exercise({ ...steps, check: (name, inspect) => steps.check(name, checked(inspect)) });
  } catch (error) {
    const code = error.message?.match(/^\{"code":"([A-Z_]+)"/)?.[1] ??
      error.message?.match(/^IPC ([a-z.]+ (?:timed out|closed))/)?.[1];
    const frame = error.stack?.match(/acceptance\/(?:product|support)\/([\w-]+\.mjs:\d+:\d+)/)?.[1];
    console.error('isolated member check interrupted', error.name, code, frame);
    if (error instanceof assert.AssertionError || error.name === 'TimeoutError' ||
        error.message?.includes('strict mode violation') || error.message?.startsWith('timed out waiting for ')) {
      await steps.check('action', checked(() => { throw error; }));
    }
    for (const phase of ['action', 'outcome', 'recovery']) steps.block(phase, 'Member scenario incomplete');
  }
}

export async function joinedNotices(visit) {
  return localMembers(async ({ root, org, peers, peerRoots, browser }) => {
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
