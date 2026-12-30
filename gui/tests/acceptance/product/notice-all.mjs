/** F27.09. Explicit action and cursor-control evidence are independent. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { delay, waitFor } from '../support/home.mjs';
import { button, from, product } from './journey.mjs';
import { badge, dismiss, joinedNotices, list, noticeDesk, popup, row, settle, show, snapshot } from './notices.mjs';
import { seedUnread, unreadChats, unreadFeed } from './unread-state.mjs';

async function allAction(page) {
  const target = button(page, /^(全部已读|全部标为已读|全部标记为已读)$/);
  if (!await target.count() && await button(popup(page), '全部').count()) {
    await button(popup(page), '全部').click();
    await popup(page).waitFor({ state: 'hidden' });
  }
  return target;
}

async function joinAnother(owner, member, name) {
  const spaceId = randomUUID();
  const { org } = await owner('org.create', { spaceId, name });
  const { link } = await owner('org.invite', { org, verifyAccount: true });
  if (!link?.startsWith('mobe://join#v4.')) throw new Error('No isolated invitation');
  const deadline = performance.now() + 90_000;
  let joined;
  do {
    try {
      joined = await member('org.join', { link });
    } catch (error) {
      const { code, data } = JSON.parse(error.message);
      if (code !== 'REQUEST_PENDING' || !data?.requestId || !Number.isSafeInteger(data.retryAfterMs) ||
          data.retryAfterMs < 0 || performance.now() + data.retryAfterMs >= deadline) {
        throw new Error('Isolated join not confirmed');
      }
      await delay(Math.max(100, data.retryAfterMs));
    }
  } while (!joined && performance.now() < deadline);
  if (!joined) throw new Error('Isolated join unavailable');
  if (joined.org !== org || joined.spaceId !== spaceId) throw new Error('New organization not joined');
  await waitFor(async () => (await list(owner)).some(event => event.target.org === org), 'new member event');
  return org;
}

async function laterEvent(session, check) {
  const { page, ipc, fixture: { clients: [second, third], events: [a, b] } } = session;
  await joinAnother(second, third, '独立通知');
  const other = await snapshot(second);
  if (other.length !== 1 || !other[0][1]) throw new Error('Second user has no independent unread event');
  await show(page, b);
  const target = await allAction(page);
  if (!await target.isVisible()) {
    await check('action', async () => assert.fail('Explicit all-read action unavailable after two joins'));
    return;
  }
  const cleared = await check('outcome', async () => {
    assert.deepEqual(await snapshot(ipc), [[b.id, true], [a.id, true]]);
    await target.click();
    await badge(page, 0);
    assert.deepEqual(await settle(session), [[b.id, false], [a.id, false]]);
    assert.equal(await target.isVisible(), false);
    if (await popup(page).isVisible()) await dismiss(page);
    await show(page, b);
    assert.equal(await target.isVisible(), false);
    assert.deepEqual(await snapshot(ipc), [[b.id, false], [a.id, false]]);
    assert.equal(session.count('notifications.seen'), 1);
    assert.deepEqual(await snapshot(second), other);
  });
  if (!cleared) return;
  const later = await joinAnother(ipc, third, '后到通知');
  await check('outcome', async () => {
    const [c] = await list(ipc);
    assert.equal(c.target.org, later);
    assert.ok(c.seq > b.seq && c.id !== b.id && c.id !== a.id);
    assert.deepEqual(await snapshot(ipc), [[c.id, true], [b.id, false], [a.id, false]]);
    const polls = session.count('notifications.status');
    await waitFor(() => session.count('notifications.status') > polls, 'next notification poll', 23_000);
    await badge(page, 1);
    if (await popup(page).isVisible()) await dismiss(page);
    await show(page, c);
    assert.equal(session.count('notifications.seen'), 1);
    assert.deepEqual(await snapshot(ipc), [[c.id, true], [b.id, false], [a.id, false]]);
    assert.deepEqual(await snapshot(second), other);
    console.log('independent user and later event still unread');
  });
}

await product('F27.09', async ({ check, block }) => {
  await noticeDesk(2, async session => {
    const { page, ipc, fixture: { events: [a, b] } } = session;
    const before = await snapshot(ipc);
    const chats = await unreadChats(session);
    const feed = await unreadFeed(ipc);
    const tasks = async () => (await ipc('workflow.list', { actor: from })).runs;
    const { agent } = await ipc('agent.create', { name: 'notice-control' });
    const { targets } = await ipc('targets', { kind: 'agent' });
    const [owner] = targets.filter(row => row.agentId === agent.agentId);
    if (!owner?.targetUri) throw new Error('Isolated task owner unavailable');
    const { graphId } = await ipc('workflow.start', {
      actor: from, operationKey: 'notification-control',
      yaml: JSON.stringify({
        version: 2, name: 'notification-control',
        nodes: [{ id: 'read', owner: owner.targetUri, task: 'notification control', role: 'review' }],
      }),
    });
    await waitFor(async () => (await tasks()).some(task => task.graphId === graphId &&
      task.state === 'running' && task.currentNode?.state === 'requested'), 'isolated workflow dispatch', 12_000);
    const originalTasks = await tasks();
    if (!graphId || !originalTasks.some(task => task.graphId === graphId)) {
      throw new Error('Isolated workflow not listed');
    }
    assert.deepEqual(chats, [1, 1]);
    assert.equal(feed.length, 2);
    await show(page, b);
    const target = await allAction(page);
    const preview = await settle(session);
    const available = await target.count() === 1;
    console.log('explicit all-read action present', available);
    await check('action', async () => {
      assert.ok(available);
      assert.deepEqual(preview, before);
      assert.equal(session.count('notifications.seen'), 0);
    });
    if (!available) return block('outcome', 'Explicit all-read action unavailable');
    await check('outcome', async () => {
      await target.click();
      await badge(page, 0);
      assert.deepEqual(await settle(session), [[b.id, false], [a.id, false]]);
      assert.equal(await target.isVisible(), false);
      assert.deepEqual(await settle(session), [[b.id, false], [a.id, false]]);
      assert.deepEqual(await unreadChats(session), chats);
      assert.deepEqual(await unreadFeed(ipc), feed);
      assert.deepEqual(await tasks(), originalTasks);
      console.log('unchanged unread chats, feed and pending task');
    });
  }, seedUnread);
  await noticeDesk(3, async ({ ipc, fixture: { events: [a, b, c] } }) => {
    await check('outcome', async () => {
      for (let i = 0; i < 2; i++) {
        const result = await ipc('notifications.seen', { throughSeq: b.seq });
        assert.equal(result.unseenCount, 1);
        assert.deepEqual(await snapshot(ipc), [[c.id, true], [b.id, false], [a.id, false]]);
      }
      console.log('old boundary replay preserves C twice');
    });
  });
  await noticeDesk(2, async session => {
    const { page, ipc, fixture: { events } } = session;
    const before = await snapshot(ipc);
    await show(page, events[1]);
    const target = await allAction(page);
    await page.context().setOffline(true);
    try {
      if (await target.isVisible() && await target.isEnabled()) await target.click();
      else return block('recovery', 'No explicit action to try while disconnected');
      await check('recovery', async () => {
        await delay(700);
        assert.deepEqual(await snapshot(ipc), before);
        assert.equal(await page.getByText(/已全部标为已读|操作成功/).count(), 0);
        await badge(page, 2);
      });
    } finally {
      await page.context().setOffline(false);
    }
  });
  await joinedNotices(session => laterEvent(session, check));
});
