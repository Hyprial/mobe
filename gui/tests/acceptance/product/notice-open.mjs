/** F27.08. Keep the same joined account and document across preview, failed open and both successful opens. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { delay, waitFor } from '../support/home.mjs';
import { observedProduct } from './daily-result.mjs';
import { finalAttempts, offlineReceipt, onlineReceipt, openReceipt, previewReceipt, recoverVisit, visitorIdentity, visitorRefusal, watchMember } from './notice-receipt.mjs';
import { badge, dismiss, joinedNotices, list, noticeDesk, popup, row, settle, show, status, visitMember } from './notices.mjs';

function observe(page, space) {
  const writes = [];
  let reply;
  const failed = new Set();
  const endpoint = new URL(page.url()).origin + '/daemon/request/';
  const request = r => {
    if (r.method() === 'POST' && r.url() === endpoint + 'notifications.seen') {
      writes.push(r.frame() === page.mainFrame() ? r.postDataJSON() : null);
      reply ??= r.response().then(response => response?.json()).catch(() => null);
    }
  };
  const refused = r => {
    if (r.method() !== 'POST' || r.frame() !== page.mainFrame() || !r.url().startsWith(endpoint)) return;
    const method = r.url().slice(endpoint.length);
    if (method === 'org.list' || (method === 'orgfs.members' && r.postDataJSON()?.spaceId === space)) failed.add(method);
  };
  page.on('request', request);
  return {
    writes: () => writes.slice(), reply: () => reply, failed,
    listen: () => page.on('requestfailed', refused),
    stop: () => {
      page.off('requestfailed', refused);
      page.off('request', request);
    },
  };
}

async function presentation(page, item, target) {
  const session = await page.context().newCDPSession(page);
  const endpoint = new URL(page.url()).origin + '/daemon/request/notifications.seen';
  const prefix = 'notice-' + randomUUID() + '-';
  const opening = { changes: [], dispatch: [] };
  let sentId;
  let tracker;
  const stop = async () => {
    try {
      if (tracker) await tracker.evaluate(handle => handle.stop()).catch(() => {});
    } finally {
      try {
        await tracker?.dispose();
      } finally {
        await session.detach();
      }
    }
  };
  try {
    const { frameTree } = await session.send('Page.getFrameTree');
    await session.send('Network.enable');
    await session.send('Performance.enable');
    session.on('Network.requestWillBeSent', ({ requestId, frameId, request, timestamp }) => {
      if (frameId !== frameTree.frame.id || request.method !== 'POST' || request.url !== endpoint) return;
      sentId = requestId;
      opening.sent = timestamp;
    });
    session.on('Network.responseReceived', ({ requestId, response }) => {
      if (requestId === sentId) opening.status = response.status;
    });
    session.on('Performance.metrics', ({ title, metrics }) => {
      if (!title.startsWith(prefix)) return;
      const time = metrics.find(entry => entry.name === 'Timestamp')?.value;
      if (!Number.isFinite(time)) return;
      const name = title.slice(prefix.length);
      if (name === 'dispatch-shown' || name === 'dispatch-hidden') opening.dispatch.push([time, name === 'dispatch-shown']);
      if (name === 'click') opening.clicked ??= time;
      if (name === 'retry') opening.retried ??= time;
      if (name === 'online') opening.online = time;
      if (name === 'shown' || name === 'hidden') opening.changes.push([time, name === 'shown']);
    });
    tracker = await row(page, item).getByRole('button').evaluateHandle(watchMember, { prefix, target, endpoint });
    return { opening, stop };
  } catch (error) {
    await stop();
    throw error;
  }
}

async function membership(ipc, org, peers) {
  const login = await ipc('onboarding.status');
  assert.ok(login.authenticated && login.deviceReady && !login.loginExpired && login.owner);
  const listed = (await ipc('org.list')).orgs.filter(entry => entry.org === org);
  assert.equal(listed.length, 1);
  const { spaceId } = listed[0];
  assert.ok(spaceId && 'group-' + spaceId === org);
  const roster = await ipc('orgfs.members', { spaceId });
  assert.ok(!roster.identityError && Array.isArray(roster.members));
  const identities = [login.owner, ...peers].map(name => {
    const matches = roster.members.filter(m => m.user === 'user:' + name);
    assert.equal(matches.length, 1);
    const [member] = matches;
    assert.equal(member.space_id, spaceId);
    assert.match(member.uidRef, /^u\..+/u);
    assert.equal(roster.members.filter(m => m.uidRef === member.uidRef).length, 1);
    return member.uidRef;
  });
  assert.equal(new Set(identities).size, 3);
  return { spaceId, identities };
}

const roster = page => page.locator('[data-org-section="members"]');
const member = (page, name) => roster(page).getByText(name, { exact: true });

async function unavailableTarget(session, { check }) {
  const { page, ipc, fixture: { events: [a, b], orgs } } = session;
  await check('recovery', async () => {
    const { space } = orgs[1];
    const peer = 'visitor-1@example.invalid';
    const members = (await ipc('orgfs.members', { spaceId: space })).members;
    visitorIdentity(members, space, peer);
    assert.equal(b.target.org, orgs[1].org);
    await show(page, b);
    const before = [[b.id, true], [a.id, true]];
    assert.deepEqual(await settle(session), before);
    assert.equal(session.count('notifications.seen'), 0);
    await row(page, b).getByRole('button').click();
    await popup(page).waitFor({ state: 'hidden' });
    const view = page.locator('.org-overview');
    const refusal = view.getByText(visitorRefusal).filter({ visible: true }).first();
    await refusal.waitFor();
    assert.deepEqual(await settle(session), before);
    assert.ok(await refusal.isVisible());
    assert.equal(await view.getByText(peer, { exact: true }).count(), 0);
    visitorIdentity((await ipc('orgfs.members', { spaceId: space })).members, space, peer);
    await badge(page, 2);
    assert.equal(session.count('notifications.seen'), 0);
    console.log('unverified membership refused, both notifications retained');
  });
}

async function sameWindow(session, expectedMember, steps, reconnect) {
  const { page, ipc, fixture: { events, org, peers } } = session;
  const { check } = steps;
  const [a, b] = events;
  const original = await membership(ipc, org, peers);
  const documentRef = await page.evaluateHandle(() => document);
  const same = async () => documentRef.evaluate(doc => doc === document).catch(() => false);
  const trace = observe(page, original.spaceId);
  const receipt = { events };
  let timing;
  let resumed = false;
  try {
    await show(page, b);
    await check('action', async () => {
      receipt.preview = await settle(session);
      await badge(page, 2);
      receipt.previewWrites = trace.writes();
      previewReceipt(receipt);
      assert.equal(session.count('notifications.seen'), 0);
    });
    timing = await presentation(page, b, expectedMember);
    receipt.opening = timing.opening;
    if (reconnect) {
      await check('recovery', async () => {
        await page.context().setOffline(true);
        try {
          trace.listen();
          await row(page, b).getByRole('button').click();
          await waitFor(() => trace.failed.size > 0, 'member target failed offline', 5500);
          receipt.offline = await settle(session);
          receipt.failed = trace.failed.size > 0;
          receipt.offlineWrites = trace.writes();
          receipt.visible = await member(page, expectedMember).first().isVisible();
          console.log('offline target', { failed: receipt.failed, visible: receipt.visible, writes: receipt.offlineWrites.length });
          offlineReceipt(receipt);
          assert.equal(await same(), true);
        } finally {
          await page.context().setOffline(false);
        }
      });
      if (!await same()) {
        await check('recovery', () => assert.fail('Original notification document lost'));
        return;
      }
      const connected = await check('recovery', async () => {
        await waitFor(async () => await page.locator('.app-sidebar').getByRole('button', { name: /^通知/ }).isVisible(),
          'notification bell after network recovery in the original window', 30000);
        assert.equal(await same(), true);
        assert.deepEqual(await membership(ipc, org, peers), original);
        resumed = await recoverVisit(receipt, {
          sample: async () => {
            if (!trace.writes().length) await delay(500);
            const items = (await list(ipc)).map(item => [item.id, item.unseen]);
            return { items, count: await status(ipc) };
          },
          writes: trace.writes,
          reveal: async () => {
            if (!await popup(page).isVisible()) await show(page, b);
          },
          retry: () => visitMember(page, b),
          wait: waitFor,
        });
      });
      if (!connected) return;
    }
    await check(reconnect ? 'recovery' : 'outcome', async () => {
      if (!reconnect) {
        if (!await popup(page).isVisible()) await show(page, b);
        assert.deepEqual(await settle(session), [[b.id, true], [a.id, true]]);
        assert.equal(session.count('notifications.seen'), 0);
        await visitMember(page, b);
      }
      for (const peer of peers) await member(page, peer).first().waitFor();
      receipt.first = await settle(session);
      receipt.firstWrites = trace.writes();
      if (await popup(page).isVisible()) await dismiss(page);
      await show(page, a);
      receipt.dots = await popup(page).locator('.notifications-row__dot--unseen').count();
      const unread = item => row(page, item).locator('.notifications-row__dot--unseen').count();
      receipt.aUnread = await unread(a);
      receipt.bUnread = await unread(b);
      receipt.reopened = await settle(session);
      await visitMember(page, b);
      await member(page, expectedMember).first().waitFor();
      receipt.repeated = await settle(session);
      receipt.reply = await trace.reply();
      receipt.original = await same();
      assert.deepEqual(await membership(ipc, org, peers), original);
      receipt.finalWrites = await finalAttempts([{ eventId: b.id }], {
        writes: trace.writes, count: () => session.count('notifications.seen'), badge: () => badge(page, 1),
        stable: async () => {
          assert.deepEqual(await settle(session), receipt.repeated);
          await badge(page, 1);
        },
      });
      console.log('same window notifications', { reconnect, resumed, original: receipt.original, writes: receipt.finalWrites.length });
      if (reconnect) openReceipt(receipt);
      else onlineReceipt(receipt);
    });
  } finally {
    trace.stop();
    try {
      await timing?.stop();
    } finally {
      await documentRef.dispose();
    }
  }
}

await observedProduct('F27.08', async steps => {
  await noticeDesk(2, session => unavailableTarget(session, steps));
  await joinedNotices((session, peer) => sameWindow(session, peer, steps, false));
  await joinedNotices((session, peer) => sameWindow(session, peer, steps, true));
});
