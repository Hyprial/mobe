/**
 * F27.02. A second isolated account sends to the original window.
 * The conversations surface only accepts group IDs for unread.list and read.mark.
 * Verify delivery by recipient history, compare all group watermarks and forbid stray marks.
 */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { recentConversation } from '../support/browser.mjs';
import { delay, waitFor } from '../support/home.mjs';
import { watchForeground } from './agent-unread.mjs';
import { visibleText } from './daily-checks.mjs';
import { inBrowser } from './journey.mjs';
import { applicationCode } from './daily-result.mjs';
import { bell, snapshot } from './notices.mjs';
import { field, item, select } from './publication.mjs';
import { assertSidebar, sidebarCounts } from './unread-state.mjs';

export async function controlMember(actor, conversationId, creator) {
  try {
    const view = await actor.call('conversations.get', { conversationId });
    assert.equal(view.self, actor.from);
    assert.equal(view.createdBy, creator);
    assert.equal(view.conversationId, conversationId);
    return true;
  } catch (error) {
    if (['CONVERSATION_NOT_FOUND', 'CONVERSATION_NOT_MEMBER'].includes(applicationCode(error))) return false;
    throw error;
  }
}

async function seedControl(a, b, org) {
  const { agent } = await a.ipc('agent.create', { name: 'control-bot' });
  const { conversationId } = await a.call('conversations.create', {
    members: [agent.agentId], title: '未读对照', idempotencyKey: randomUUID(),
  });
  assert.match(conversationId, /^g\./u);
  await a.call('conversations.members.add', {
    conversationId, member: 'org/' + org + '/' + b.from, idempotencyKey: randomUUID(),
  });
  await a.call('conversations.post', {
    conversationId, message: '群内起始', summary: '群内起始', idempotencyKey: randomUUID(),
  });
  await waitFor(() => controlMember(b, conversationId, a.from), 'other member in control group', 45000);
  const message = '群内保留' + randomUUID().slice(0, 5);
  const result = await b.call('conversations.post', {
    conversationId, message, summary: message, idempotencyKey: randomUUID(),
  });
  assert.ok(result.messageId && result.conversationId === conversationId);
  await waitFor(async () => {
    const { items } = await a.call('conversations.unread.list', {});
    return items?.some(row => row.conversationId === conversationId && row.preview?.messageId === result.messageId);
  }, 'unread control receipt', 45000);
  return { conversationId, messageId: result.messageId, message };
}

export async function groupSnapshot(actor, control) {
  const { items } = await actor.call('conversations.unread.list', {});
  assert.ok(Array.isArray(items) && items.length === 1);
  const [row] = items;
  assert.equal(row.conversationId, control.conversationId);
  assert.equal(row.unreadCount, 1);
  assert.ok(row.lastReadMessageId === null || typeof row.lastReadMessageId === 'string' && row.lastReadMessageId.trim());
  assert.notEqual(row.lastReadMessageId, control.messageId);
  assert.equal(row.preview?.messageId, control.messageId);
  assert.equal(row.preview.excerpt, control.message);
  assert.equal(row.preview.bodyOmitted, false);
  return items;
}

export function received(a, b, ref, sent, page) {
  if (a.address === b.address || ref.peer !== b.address || !sent.messageId || !sent.message ||
      !sent.conversationId || ref.legacyConversationId !== sent.conversationId ||
      page?.ok !== true || page.conversationId !== ref.conversationId ||
      page.legacyConversationId !== sent.conversationId || !Array.isArray(page.entries)) return false;
  const rows = page.entries.filter(row => row.messageId === sent.messageId || row.message === sent.message);
  if (rows.length !== 1) return false;
  const [row] = rows;
  return row.from === b.address && row.to === a.address && row.conversationId === sent.conversationId &&
    row.messageId === sent.messageId && row.message === sent.message && row.kind === 'message' &&
    row.messageClass !== 'system' && row.bodyOmitted === undefined && (!row.author || row.author === b.address);
}

export async function initialDirect(check, phase, view, active) {
  console.log('private initial control', { phase, counts: view?.counts, total: view?.total });
  if (!await check(phase, () => {
    assert.deepEqual(view?.counts, [0, 0, 1]);
    assert.deepEqual(view.selected, [active]);
  })) return false;
  await check(phase, () => assertSidebar(view, [0, 0, 1], active));
  return true;
}

export function matchesWindow(expected, actual) {
  const { mode, direct, other, message } = expected;
  const current = mode === 'current';
  const count = Number(!current);
  if (!actual?.anchor || !actual.unchanged || actual.popup || !message || (!current && actual.preview !== message) ||
      actual.body !== (current ? message : null) || !Array.isArray(actual.marks) ||
      actual.marks.length !== 0) return false;
  try {
    assertSidebar(actual.sidebar, [count, 0, 1], current ? direct : other);
    return true;
  } catch (error) {
    if (error instanceof assert.AssertionError) return false;
    throw error;
  }
}

export async function beforeClick({ sample, click, active, wait = waitFor }) {
  const label = 'private message before user interaction';
  try {
    await wait(async () => !await active() || await sample(), label, 11000);
  } catch (error) {
    if (error.message !== 'timed out waiting for ' + label) throw error;
  }
  if (!await active()) return 'BLOCKED';
  const before = await sample();
  if (!await active()) return 'BLOCKED';
  try {
    if (!await click()) {
      console.log('private message blank control unavailable', { before });
      return before ? 'BLOCKED' : 'FAIL';
    }
    const after = await sample();
    console.log('private message before and after blank click', { before, after });
    if (!before) return 'FAIL';
    if (!await active()) return 'BLOCKED';
    return after ? 'PASS' : 'FAIL';
  } catch (error) {
    if (before) throw error;
    console.log('private message control interrupted after failure', error.name);
    return 'FAIL';
  }
}

async function send(writer, reader, label, ref) {
  const idempotencyKey = randomUUID();
  const message = label + idempotencyKey.slice(0, 5);
  const result = await writer.ipc('message.send', {
    from: writer.address, to: [reader.address], message, summary: message, idempotencyKey,
    ...(ref ? { conversationId: ref.legacyConversationId } : {}),
  });
  assert.ok(result.ok && result.messageId && result.conversationId);
  assert.equal(result.operationId, idempotencyKey);
  assert.equal(result.actingPrincipal, writer.address);
  assert.equal(result.deliveries.length, 1);
  const [receipt] = result.deliveries;
  assert.equal(receipt.target, reader.address);
  assert.equal(receipt.accepted, true);
  assert.notEqual(receipt.duplicate, true);
  assert.equal(receipt.messageId, result.messageId);
  assert.equal(receipt.conversationId, result.conversationId);
  if (ref) assert.equal(result.conversationId, ref.legacyConversationId);
  return { message, messageId: result.messageId, conversationId: result.conversationId };
}

async function establish(a, peer, label) {
  const sent = await send(a, peer, label);
  const list = await a.ipc('conversations.list', { from: a.address, limit: 100 });
  const matches = list.conversations.filter(head => head.peer === peer.address);
  assert.equal(matches.length, 1);
  const [ref] = matches;
  assert.ok(ref.conversationId);
  assert.equal(ref.legacyConversationId, sent.conversationId);
  return { ref, anchor: sent.messageId };
}

async function blank(page) {
  const point = await page.evaluate(() => {
    const chat = document.querySelector('[data-page="chat"]');
    if (!chat) return null;
    const area = chat.getBoundingClientRect();
    for (let y = area.y + 80; y < area.bottom - 110; y += 18) {
      const x = area.x + area.width / 2;
      const el = document.elementFromPoint(x, y);
      if (el && chat.contains(el) && !el.closest('button,a,[role="button"],input,textarea,[tabindex]:not([tabindex="-1"]),[contenteditable],li') &&
          !Array.from(el.childNodes).some(node => node.nodeType === 3 && node.textContent.trim())) return { x, y };
    }
    return null;
  });
  if (!point) return false;
  await page.mouse.click(point.x, point.y);
  await delay(700);
  return true;
}

async function monitor({ a, b, browser, session, directChat, otherChat, control }, { check, block }, active) {
  const { page } = session;
  const { ref } = directChat;
  const direct = ref.conversationId;
  const other = otherChat.ref.conversationId;
  const conversations = [direct, other, control.conversationId];
  const notifications = await snapshot(a.ipc);
  const badge = await bell(page).getAttribute('aria-label');
  const groupState = () => groupSnapshot(a, control);
  const original = await groupState();
  const marks = [];
  const history = async () => a.ipc('conversations.history', {
    from: a.address, conversationId: direct, mode: 'tail', limit: 20,
  });
  const verify = async sent => {
    assert.ok(received(a, b, ref, sent, await history()));
    assert.deepEqual(await groupState(), original);
    assert.deepEqual(await snapshot(a.ipc), notifications);
    assert.equal(marks.length, 0);
  };
  let popup = false;
  const opened = () => { popup = true; };
  page.on('popup', opened);
  const modal = async dialog => { popup = true; await dialog.dismiss().catch(() => {}); };
  page.on('dialog', modal);
  const record = request => {
    if (request.method() !== 'POST' || !request.url().endsWith('/daemon/request/conversations.read.mark')) return;
    marks.push(request);
  };
  page.on('request', record);
  const otherDraft = '稍后回覆';
  const body = messageId => visibleText(item(page, messageId).locator('.chat-message__bubble'));
  const deliver = async (mode, phase, active) => {
    if (!await active()) return block(phase, 'Window focus unavailable');
    popup = false;
    let sent;
    const delivered = await check(phase, async () => {
      sent = await send(b, a, { current: '当前', other: '另窗', background: '后台' }[mode], ref);
      await waitFor(async () => received(a, b, ref, sent, await history()),
        'incoming private receipt on the receiving daemon', 30000);
    });
    if (!delivered) return block(phase, 'Private delivery unconfirmed');
    console.log('private receipt verified', mode);
    return { mode, direct, other, message: sent.message, id: sent.messageId, sent };
  };
  const observe = async (expected, phase, foreground) => {
    if (!expected) return;
    const { mode, id } = expected;
    const current = mode === 'current';
    let last;
    const sample = async () => {
      const sidebar = await sidebarCounts(page, conversations);
      const preview = await visibleText(recentConversation(page, direct).locator('.ui-list-row__subtitle'));
      const shown = await body(id);
      const anchor = await item(page, current ? directChat.anchor : otherChat.anchor).isVisible() &&
        (current || await field(page).inputValue() === otherDraft);
      const unchanged = await bell(page).getAttribute('aria-label') === badge;
      const overlay = popup || await page.locator('[role="dialog"]:visible, [role="alertdialog"]:visible, .notifications-popover:visible').count() > 0;
      last = { mode, counts: sidebar?.counts, total: sidebar?.total, preview: preview === expected.message,
        body: shown === expected.message, anchor, unchanged, popup: overlay, marks: marks.length };
      return matchesWindow(expected, { sidebar, preview, body: shown, anchor, unchanged, popup: overlay, marks });
    };
    await check(phase, async () => {
      const result = await beforeClick({ sample, click: () => {
        console.log('private before', last);
        return blank(page);
      }, active: foreground });
      console.log('private after', last);
      if (result === 'BLOCKED') return block(phase, 'No verified observation before a blank click');
      assert.equal(result, 'PASS');
    });
    await check(phase, () => verify(expected.sent));
  };
  try {
    if (!await check('action', async () => {
      await select(page, direct);
      await item(page, directChat.anchor).waitFor();
      assert.ok(badge && /^通知/.test(badge));
    }) || !await initialDirect(check, 'action', await sidebarCounts(page, conversations), direct)) {
      block('outcome', 'Initial direct conversation unavailable');
      block('recovery', 'Initial direct conversation unavailable');
      return;
    }
    await observe(await deliver('current', 'outcome', active), 'outcome', active);
    if (!await check('action', async () => {
      await select(page, other);
      await item(page, otherChat.anchor).waitFor();
      await field(page).fill(otherDraft);
    }) || !await initialDirect(check, 'action', await sidebarCounts(page, conversations), other)) {
      block('outcome', 'Other conversation unavailable');
      block('recovery', 'Other conversation unavailable');
      return;
    }
    const incoming = await deliver('other', 'outcome', active);
    await observe(incoming, 'outcome', active);
    if (!incoming) return block('recovery', 'Other conversation delivery not confirmed');
    if (!await check('recovery', async () => {
      await select(page, direct);
      await waitFor(async () => {
        const view = await sidebarCounts(page, conversations);
        return view?.counts?.[0] === 0 && view.selected[0] === direct && await body(incoming.id) === incoming.message;
      }, 'clear direct unread after opening');
      if (!await initialDirect(check, 'recovery', await sidebarCounts(page, conversations), direct)) {
        assert.fail('Direct conversation was not cleared');
      }
      await verify(incoming.sent);
      await select(page, other);
      await item(page, otherChat.anchor).waitFor();
      await field(page).fill(otherDraft);
    })) return;
    const tabs = await browser.newBrowserCDPSession();
    const primary = await page.context().newCDPSession(page);
    let tab;
    try {
      const { targetInfo } = await primary.send('Target.getTargetInfo');
      tab = await tabs.send('Target.createTarget', { url: 'about:blank', browserContextId: targetInfo.browserContextId });
      await tabs.send('Target.activateTarget', tab);
      await delay(250);
      const away = await page.evaluateHandle(() => {
        let interrupted = document.hasFocus();
        const focus = () => { interrupted = true; };
        window.addEventListener('focus', focus);
        return {
          continuous: () => !interrupted && !document.hasFocus(),
          stop: () => window.removeEventListener('focus', focus),
        };
      });
      let expected;
      try {
        const background = () => away.evaluate(guard => guard.continuous());
        if (!await background()) return block('recovery', 'Background focus unavailable');
        console.log('secondary page in front', await page.evaluate(() => document.visibilityState));
        expected = await deliver('background', 'recovery', background);
        if (!expected) return;
        await delay(1300);
        if (!await background()) return block('recovery', 'Background focus interrupted');
        await check('recovery', () => verify(expected.sent));
      } finally {
        await away.evaluate(guard => guard.stop());
        await away.dispose();
      }
      await watchForeground(page, focused => observe(expected, 'recovery', focused));
    } finally {
      if (tab) await tabs.send('Target.closeTarget', tab);
      await primary.detach();
      await tabs.detach();
    }
  } finally {
    page.off('request', record);
    page.off('popup', opened);
    page.off('dialog', modal);
  }
}

export async function memberUnread({ a, b, c, browser, org }, steps) {
  let directChat, otherChat, control;
  if (!await steps.check('action', async () => {
    control = await seedControl(a, b, org);
    await groupSnapshot(a, control);
    directChat = await establish(a, b, '开场');
    otherChat = await establish(a, c, '对照');
    assert.notEqual(directChat.ref.conversationId, otherChat.ref.conversationId);
  })) {
    steps.block('outcome', 'No verified private conversations');
    steps.block('recovery', 'No verified private conversations');
    return;
  }
  await steps.check('action', () => inBrowser({ ...a, browser, visit: session => watchForeground(session.page, active =>
    monitor({ a, b, browser, session, directChat, otherChat, control }, steps, active)) }));
}
