/** F27.02. Exercise a local Agent reply while another conversation stays open. */
import assert from 'node:assert/strict';
import { recentConversation } from '../support/browser.mjs';
import { OWNER, delay, pairedUserId, waitFor } from '../support/home.mjs';
import { clearedConversation, visibleText } from './daily-checks.mjs';
import { from } from './journey.mjs';
import { assertSidebar, sidebarCounts } from './unread-state.mjs';
import { badge, noticeDesk, snapshot } from './notices.mjs';
import { conversation, field, item, select } from './publication.mjs';

async function existingChat(ipc) {
  const { agent } = await ipc('agent.create', { name: 'inbox-helper' });
  const { targetUri: sender } = (await ipc('targets', { kind: 'agent' })).targets.find(t => t.agentId === agent.agentId);
  const { targetUri: owner } = (await ipc('targets', { kind: 'user' })).targets.find(t => t.status === 'local-inbox');
  assert.equal(owner, 'user:u.' + pairedUserId(OWNER));
  const first = await ipc('message.send', {
    from: owner, to: [sender], message: '请核对日程', summary: '核对日程', idempotencyKey: 'unread-agent-start',
  });
  const { conversations } = await ipc('conversations.list', { from: owner });
  const matches = conversations.filter(r => r.legacyConversationId === first.conversationId && r.peer === sender);
  assert.equal(matches.length, 1);
  const { conversationId: direct } = matches[0];
  const { conversationId: other } = await ipc('conversations.create', {
    from, title: '日测讨论', members: [agent.agentId], idempotencyKey: 'unread-background-group',
  });
  const anchor = await ipc('conversations.post', {
    from, conversationId: other, message: '另一会话', summary: '另一会话', idempotencyKey: 'unread-background-message',
  });
  return { direct, sender, owner, legacy: first.conversationId, other, anchor: anchor.messageId };
}

export async function watchForeground(page, visit) {
  const focus = await page.context().newCDPSession(page);
  try {
    await focus.send('Emulation.setFocusEmulationEnabled', { enabled: false });
    await page.bringToFront();
    await observeFocus(page, visit);
  } finally {
    await focus.detach();
  }
}

async function observeFocus(page, visit) {
  const watcher = await page.evaluateHandle(() => {
    const foreground = () => document.visibilityState === 'visible' && document.hasFocus();
    let lost = !foreground();
    const invalidate = () => { lost = true; };
    window.addEventListener('blur', invalidate);
    document.addEventListener('visibilitychange', invalidate);
    return {
      active() {
        if (!foreground()) invalidate();
        return !lost;
      },
      stop() {
        window.removeEventListener('blur', invalidate);
        document.removeEventListener('visibilitychange', invalidate);
      },
    };
  });
  try {
    await visit(() => watcher.evaluate(state => state.active()));
  } finally {
    try {
      await watcher.evaluate(state => state.stop());
    } finally {
      await watcher.dispose();
    }
  }
}

async function observe({ page, ipc, fixture: { data } }, { check, block }, focused) {
  const { direct, sender, owner, legacy, other, anchor } = data;
  const notifications = await snapshot(ipc);
  const recent = recentConversation(page, direct);
  const count = recent.locator('.ui-list-row__badge > [aria-hidden="true"]');
  await select(page, other);
  await item(page, anchor).waitFor();
  await recent.waitFor();
  const available = async (...steps) => {
    if (await focused()) return true;
    for (const step of steps) block(step, 'Continuous foreground observation unavailable');
    return false;
  };
  const whileFocused = async (predicate, label, timeout, phases = ['recovery']) => {
    try {
      await waitFor(async () => !await focused() || await predicate(), label, timeout);
    } catch (error) {
      if (error.message === 'timed out waiting for ' + label && !await available(...phases)) return false;
      throw error;
    }
    return available(...phases);
  };
  const waitForReply = async (id, text) => {
    const reply = item(page, id).getByText(text, { exact: true }).first();
    return whileFocused(() => reply.isVisible(), 'Agent reply in the selected conversation');
  };
  if (!await available('action', 'outcome', 'recovery')) return;
  const draft = '未发出的讨论意见';
  await field(page).fill(draft);
  const observed = () => sidebarCounts(page, [direct, other]);
  await check('action', async () => assertSidebar(await observed(), [0, 0], other));
  const message = '已确认明天的日程';
  if (!await available('action', 'outcome', 'recovery')) return;
  let incoming;
  const delivered = await check('action', async () => {
    assert.equal(await count.count(), 0);
    const sent = await ipc('message.send', {
      from: sender, to: [owner], conversationId: legacy, message, summary: message, idempotencyKey: 'unread-agent-reply',
    });
    assert.ok(sent.messageId);
    const rows = (await conversation(ipc, direct)).filter(r => r.messageId === sent.messageId);
    assert.equal(rows.length, 1);
    assert.equal(rows[0].from, sender);
    assert.equal(rows[0].to, owner);
    assert.equal(rows[0].conversationId, legacy);
    assert.equal(rows[0].message, message);
    incoming = sent.messageId;
    assert.ok(await item(page, anchor).isVisible());
  });
  if (!delivered) {
    block('outcome', 'Agent reply not verified in the original conversation');
    block('recovery', 'Agent reply unavailable');
    return;
  }
  if (!await available('outcome', 'recovery')) return;
  const shown = await check('outcome', async () => {
    try {
      if (!await whileFocused(async () => (await visibleText(count)) === '1',
        'visible Agent unread badge', 11000, ['outcome', 'recovery'])) return;
    } finally {
      console.log('Agent reply in history', { originalWindow: await item(page, anchor).isVisible(),
        draftIntact: await field(page).inputValue() === draft, oneUnread: (await visibleText(count)) === '1' });
    }
    if (!await available('outcome', 'recovery')) return;
    assert.equal(await visibleText(count), '1');
    assert.ok(await item(page, anchor).isVisible());
    assert.equal(await field(page).inputValue(), draft);
    assert.deepEqual(await snapshot(ipc), notifications);
    await badge(page, 2);
  });
  if (!await available('outcome', 'recovery')) return;
  await check('outcome', async () => assertSidebar(await observed(), [1, 0], other));
  if (!await available('outcome', 'recovery')) return;
  await check('recovery', async () => {
    await recent.click();
    if (!await waitForReply(incoming, message)) return;
    if (!await whileFocused(() => clearedConversation(recent, direct), 'selected Agent chat without unread badge', 6000)) return;
    assert.deepEqual(await snapshot(ipc), notifications);
    await badge(page, 2);
    assert.ok(await clearedConversation(recent, direct));
    assertSidebar(await observed(), [0, 0], direct);
  });
  if (!await available('recovery')) return;
  await check('recovery', async () => {
    assert.ok(await item(page, incoming).isVisible());
    if (!await available('recovery')) return;
    assert.ok(await clearedConversation(recent, direct));
    const next = '正在查看时收到第二条答复';
    const sent = await ipc('message.send', {
      from: sender, to: [owner], conversationId: legacy, message: next, summary: next,
      idempotencyKey: 'unread-agent-active',
    });
    assert.ok(sent.messageId && sent.messageId !== incoming);
    const matches = (await conversation(ipc, direct)).filter(row => row.messageId === sent.messageId);
    assert.equal(matches.length, 1);
    const [row] = matches;
    assert.deepEqual([row.from, row.to, row.conversationId, row.message], [sender, owner, legacy, next]);
    if (!await available('recovery')) return;
    if (!await waitForReply(sent.messageId, next)) return;
    assert.equal(await item(page, sent.messageId).count(), 1);
    assertSidebar(await observed(), [0, 0], direct);
    await delay(1400);
    if (!await available('recovery')) return;
    assert.equal(await item(page, sent.messageId).count(), 1);
    assertSidebar(await observed(), [0, 0], direct);
    assert.deepEqual(await snapshot(ipc), notifications);
    await badge(page, 2);
  });
  await available('recovery');
  if (!shown) block('recovery', 'Cannot verify clearing a badge that did not appear');
}

export async function agentUnread(steps) {
  await noticeDesk(2, session => watchForeground(session.page, focused =>
    observe(session, steps, focused)), existingChat);
}
