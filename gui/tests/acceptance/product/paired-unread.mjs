/**
 * F27.02. Only B opens the second conversation. A observes the original window and the personal read position.
 * The paired recorder starts at BLOCKED. Without a baseline, later checks can still record an independent failure
 * but cannot attest the change in totals or the original read position.
 */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { recentConversation } from '../support/browser.mjs';
import { delay } from '../support/home.mjs';
import { badge, snapshot, status } from './notices.mjs';
import { admission, history, pairedProduct, personal, requireLab, sameSpace, spaceProof, until } from './paired-session.mjs';
import { exactCounts, orderedUnread, pairedCounts, sidebarCounts } from './unread-state.mjs';

async function positionVersion(member, spaceId) {
  const { nodes } = await member.ipc('orgfs.ls', { spaceId, path: '' });
  if (!nodes.some(row => row.name === 'personal' && !row.deleted)) return null;
  const folder = await member.ipc('orgfs.ls', { spaceId, path: 'personal' });
  if (!folder.nodes.some(row => row.name === 'block-state.blocks' && !row.deleted)) return null;
  const file = await member.ipc('orgfs.stat', { spaceId, path: 'personal/block-state.blocks' });
  requireLab(file.space_id === spaceId && !file.deleted && file.version);
  return file.version;
}

async function control({ member, groups }, message) {
  const row = await member.call('conversations.post', {
    conversationId: groups[0], message, summary: message, idempotencyKey: randomUUID(),
  });
  requireLab(row.conversationId === groups[0] && row.messageId, 'groups');
}

async function receive({ member, groups }, prefix) {
  const matches = row => row.from === member.from && row.message?.startsWith(prefix);
  const entries = await until(() => history(member, groups[0]), rows => rows.some(matches), 95000);
  const signals = entries.filter(matches);
  requireLab(signals.length === 1);
  return signals[0].message;
}

async function rendezvous(lab) {
  const first = lab.pair.role === 'A';
  if (first) await control(lab, spaceProof(lab));
  const received = await receive(lab, first ? 'space B ' : 'space A ');
  if (!first) await control(lab, spaceProof(lab));
  requireLab(sameSpace(lab, received), 'account');
}

async function seed({ pair, sender, groups }) {
  if (!sender) return undefined;
  const ids = [];
  for (const [index, conversationId] of groups.entries()) {
    const message = pair.marker + ' unread ' + (index + 1);
    const row = await sender.call('conversations.post', {
      conversationId, kind: 'message', message, summary: message, idempotencyKey: randomUUID(),
    });
    requireLab(row.messageId);
    ids.push(row.messageId);
  }
  return ids;
}

async function delivery({ member, groups, creator }, issued) {
  const entries = await until(
    () => Promise.all(groups.map(async id => (await history(member, id)).filter(row => row.from === creator))),
    rows => rows.every(items => items.length > 0),
    120000,
  );
  requireLab(entries.every(items => items.length === 1 && items[0].from === creator));
  const rows = entries.map(items => items[0]);
  const marker = rows[0].message?.match(/^(mobe-pair-[0-9a-f]{32}) unread 1$/)?.[1];
  requireLab(marker && rows[1].message === marker + ' unread 2');
  const ids = rows.map(row => row.messageId);
  requireLab(ids.every(Boolean) && ids[0] !== ids[1] && (!issued || ids.every((id, i) => id === issued[i])));
  return { marker, ids };
}

async function read({ member, groups }, baseline) {
  const { items } = await member.call('conversations.unread.list', { conversationIds: groups });
  assert.ok(Array.isArray(items));
  if (baseline) {
    for (const [index, id] of groups.entries()) {
      if (baseline[index] !== undefined) continue;
      const matching = items.filter(item => item?.conversationId === id);
      if (matching.length === 1) baseline[index] = position(matching[0]);
    }
  }
  return orderedUnread(groups, items);
}

function position({ lastReadMessageId: id }) {
  return id === null || (typeof id === 'string' && id.trim().length > 0) ? id : undefined;
}

function checkPositions(items, ids, before) {
  const [first, second] = items.map(position);
  assert.equal(second, ids[1]);
  assert.deepEqual(items.map(row => row.unreadCount), [1, 0]);
  assert.notEqual(first, undefined);
  assert.notEqual(first, ids[0]);
  if (before?.[0] !== undefined) assert.equal(first, before[0]);
}

function observedMismatch(view, expected) {
  if (!view) return false;
  if (view.counts.some((count, i) => Number.isSafeInteger(count) && count !== expected[i])) return true;
  if (!Number.isSafeInteger(view.total)) return false;
  const extra = view.others.reduce((sum, [, count]) => sum + count, view.main ?? 0);
  return view.total !== extra + expected[0] + expected[1];
}

async function totals(lab, expected, { before, active, baseline }) {
  const { session: { page }, groups } = lab;
  const matches = view => before ? pairedCounts(view, expected, before, active) : exactCounts(view, expected, active);
  const view = await until(() => sidebarCounts(page, groups), matches, 11500);
  const valid = matches(view);
  if (baseline) {
    if (valid) baseline.view = view;
    else baseline.sidebarMismatch = observedMismatch(view, expected);
  }
  const rows = await read(lab, baseline?.positions);
  const backend = rows.map(row => row.unreadCount);
  console.log('chat totals', lab.pair.role, 'backend', ...backend, 'visible', view?.counts, 'total', view?.total);
  assert.deepEqual(backend, expected);
  assert.ok(valid);
  return rows;
}

async function checkContext(lab, space, before, bellCount) {
  const { member, session, groups, admissions, org } = lab;
  assert.equal(await personal(member), space);
  for (const [index, id] of groups.entries()) {
    const current = await admission(member, org, id);
    assert.equal(current.joinId, admissions[index].joinId);
  }
  assert.deepEqual(await snapshot(member.ipc), before);
  await badge(session.page, bellCount);
}

async function incoming(lab) {
  const { member, homeId: space } = lab;
  await rendezvous(lab);
  const before = await snapshot(member.ipc);
  const bellCount = await status(member.ipc);
  const originalVersion = await positionVersion(member, space);
  const issued = await seed(lab);
  const { marker, ids } = await delivery(lab, issued);
  return { before, bellCount, originalVersion, marker, ids };
}

await pairedProduct('F27.02', async lab => {
  const { member, pair, groups, session, step, observe, homeId: space } = lab;
  const { before, bellCount, originalVersion, marker, ids } = lab.setup;
  observe(member, marker);
  const { page } = session;
  const writes = () => session.count('conversations.read.mark');
  const originalWrites = writes();
  const initial = { positions: [] };
  let complete = false;
  const verifyLater = async (phase, verify) => {
    if (complete) return step(phase, verify);
    try {
      await verify();
    } catch (error) {
      await step(phase, () => { throw error; });
    }
  };
  const afterRead = async active => {
    const rows = await totals(lab, [1, 0], { before: initial.view, active });
    checkPositions(rows, ids, initial.positions);
    await checkContext(lab, space, before, bellCount);
  };
  await step('action', async () => {
    const expected = [1, 1];
    const first = await read(lab, initial.positions);
    const positions = first.map(position);
    const checkInitial = () => {
      assert.deepEqual(first.map(row => row.unreadCount), expected);
      assert.ok(!initial.sidebarMismatch);
      positions.forEach((id, i) => {
        assert.notEqual(id, undefined);
        assert.notEqual(id, ids[i]);
      });
    };
    let rows;
    try {
      rows = await totals(lab, expected, { baseline: initial });
    } catch (error) {
      await verifyLater('action', checkInitial);
      throw error;
    }
    checkInitial();
    assert.deepEqual(rows.map(position), positions);
    complete = true;
    await checkContext(lab, space, before, bellCount);
    assert.equal(writes(), originalWrites);
  });
  const ready = marker + ' window open';
  if (pair.role === 'B') {
    requireLab(await receive(lab, ready) === ready);
    await verifyLater('outcome', async () => {
      const [response] = await Promise.all([
        page.waitForResponse(r => r.url().endsWith('/conversations.read.mark')),
        recentConversation(page, groups[1]).click(),
      ]);
      assert.equal(response.status(), 200);
      assert.equal(writes(), originalWrites + 1);
      checkPositions(await read(lab), ids, initial.positions);
      await afterRead(groups[1]);
    });
  } else {
    await control(lab, ready);
    await verifyLater('outcome', async () => {
      const synced = await until(() => read(lab), items => items[1]?.lastReadMessageId === ids[1], 90000);
      checkPositions(synced, ids, initial.positions);
      assert.equal(writes(), originalWrites);
      await afterRead();
    });
  }
  await verifyLater('recovery', async () => {
    await page.context().setOffline(true);
    try {
      await delay(1200);
    } finally {
      await page.context().setOffline(false);
    }
    await page.reload({ waitUntil: 'domcontentloaded' });
    const synced = await until(() => read(lab), items => items[1]?.lastReadMessageId === ids[1], 15000);
    checkPositions(synced, ids, initial.positions);
    const revision = await positionVersion(member, space);
    assert.ok(revision && revision !== originalVersion);
    await afterRead();
  });
}, incoming);
