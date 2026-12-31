/** F24.02. Distinguish quoting into a publication from replying in chat. */
import assert from 'node:assert/strict';
import { chatPage, recentConversation } from '../support/browser.mjs';
import { delay, waitFor } from '../support/home.mjs';
import { selectedGroup } from './reader-evidence.mjs';
import { button, from, postCard } from './journey.mjs';
import { observedProduct } from './daily-result.mjs';
import { cancelDraft, checkDraft, openDraft } from './draft-dialog.mjs';
import { matchesPublication, visibleText } from './daily-checks.mjs';
import { openActions, quoteEvidence } from './publication-actions.mjs';
import { backToPost, viewPublication } from './publication-entries.mjs';
import { quoted } from './post-room.mjs';
import { compose, field, item, labels, listed, method, mode, select, tags, text, verifySingle, writer } from './publication.mjs';

async function confirmSelection(page, id) {
  const current = page.getByRole('navigation', { name: '最近对话' }).locator('[data-conversation-id] [aria-current="true"]');
  const matches = async () => {
    const target = recentConversation(page, id);
    if (await target.count() !== 1 || !await target.isVisible()) return false;
    const ids = await current.evaluateAll(rows => rows.map(row => row.closest('[data-conversation-id]').dataset.conversationId));
    return selectedGroup(ids, id);
  };
  await waitFor(matches, 'original group or intended second group selected', 3500);
  assert.ok(await matches());
}

async function onlySource(area, selected, other) {
  assert.equal(await visibleText(area.getByText(selected.message, { exact: true })), selected.message);
  assert.equal(await area.getByText(other.message, { exact: true }).count(), 0);
  const ids = await area.locator('[data-quote-id]').evaluateAll(nodes => nodes.map(node => node.dataset.quoteId));
  if (ids.length) assert.deepEqual(ids, [selected.messageId]);
}

async function quote(session, source, other, publisher) {
  const { page, group } = session;
  await confirmSelection(page, group);
  const selected = item(page, source.messageId);
  assert.equal(await visibleText(selected.locator('.chat-message__bubble')), source.message);
  assert.equal(await button(selected, /引用到动态|发动态|引用发动态/).count(), 0);
  const menu = await openActions(selected, 'data-message-id', source.messageId);
  const entry = menu.getByRole('menuitem', { name: /^(引用到动态|发动态)$/ });
  assert.equal(await entry.count(), 1);
  await entry.click();
  const dialog = page.getByRole('dialog').filter({ has: button(page, '确认发布') });
  await dialog.waitFor();
  await onlySource(dialog, source, other);
  const body = dialog.getByRole('textbox', { name: '正文', exact: true });
  const tagInput = dialog.getByRole('textbox', { name: '标签', exact: true });
  assert.ok(await body.isEditable() && await tagInput.isEditable());
  assert.ok(matchesPublication(await visibleText(dialog.getByText(/^发布人/)),
    await visibleText(dialog.getByText(/^可见范围/)), publisher, '项目协作群'));
  return { dialog, body, tagInput };
}

async function isolation(session, before, publisher) {
  const { page, originals: [a, b], fixture: { groups }, history, count } = session;
  const unchanged = async () => {
    assert.deepEqual(await history(), before);
    assert.equal(count(method) + count('conversations.post'), 0);
  };
  await unchanged();
  for (const group of [groups[1], groups[0]]) {
    await select(page, group);
    await confirmSelection(page, group);
    assert.equal(await field(page).inputValue(), '');
    assert.equal(await chatPage(page).locator('.chat-quote-chip').count(), 0);
    const draft = await openDraft(page);
    await checkDraft(draft, true);
    assert.equal(await draft.dialog.locator('blockquote, [data-quote-id]').count(), 0);
    for (const source of [a, b]) assert.equal(await draft.dialog.getByText(source.message, { exact: true }).count(), 0);
    await cancelDraft(draft);
    await confirmSelection(page, group);
    await unchanged();
  }
  const fresh = await quote(session, a, b, publisher);
  await checkDraft(fresh, true);
  await onlySource(fresh.dialog, a, b);
  await cancelDraft(fresh);
  const restored = await quote(session, b, a, publisher);
  await checkDraft(restored);
  await onlySource(restored.dialog, b, a);
  await cancelDraft(restored);
  await unchanged();
}

async function sendSelected(session, source, other, publisher, restored) {
  const { page, history, group, count } = session;
  const message = restored ? text : '另一条消息的独立说明';
  const topics = restored ? ['进度', '发布'] : ['合作', '计划'];
  const before = [count('conversations.post'), count(method)];
  const draft = await quote(session, source, other, publisher);
  await checkDraft(draft, !restored);
  if (!restored) {
    await draft.body.fill(message);
    await draft.tagInput.fill(topics.join(', '));
  }
  await onlySource(draft.dialog, source, other);
  assert.deepEqual([count('conversations.post'), count(method)], before);
  await button(draft.dialog, '确认发布').click();
  await draft.dialog.waitFor({ state: 'hidden' });
  const rows = (await history()).filter(row => row.message === message || row.replyTo?.messageId === source.messageId);
  assert.equal(rows.length, 1);
  const [row] = rows;
  assert.ok(row.messageId && row.messageId !== source.messageId);
  const ref = { conversationId: group, blockId: row.messageId };
  const post = await verifySingle(session, ref);
  const expected = { ...ref, source: source.messageId, excerpt: source.message,
    user: from, title: '项目协作群', publisher, message, tags: topics };
  assert.ok(quoteEvidence(expected, row, post));
  const listing = await listed(session, ref);
  assert.equal(listing.length, 1);
  assert.ok(quoteEvidence(expected, row, listing[0]));
  await quoted(page, row.messageId, source.messageId, message, source.message);
  const card = item(page, row.messageId);
  assert.equal(await card.locator('[data-quote-id]').count(), 1);
  await onlySource(card, source, other);
  assert.ok((await card.getByRole('article').innerText()).includes(message));
  assert.deepEqual([count('conversations.post'), count(method)], before.map(n => n + 1));
  await viewPublication(session, expected, 'chat', { writes: before[1] + 1, code: 'F24.02' });
  try {
    const feed = postCard(page, ref);
    await onlySource(feed, source, other);
    const quote = feed.locator('[data-quote-id]');
    assert.equal(await quote.count(), 1);
    assert.equal(await quote.getAttribute('data-quote-id'), source.messageId);
    assert.equal(await visibleText(quote.locator('.feed-card__quote-label')), '引用自 ' + publisher);
    assert.equal(await visibleText(quote.locator('.feed-card__quote-text')), source.message);
  } finally {
    await backToPost(page, ref);
  }
  await quoted(page, row.messageId, source.messageId, message, source.message);
  await onlySource(item(page, row.messageId), source, other);
  const cleared = await quote(session, source, other, publisher);
  await checkDraft(cleared, true);
  await cancelDraft(cleared);
  assert.deepEqual([count('conversations.post'), count(method)], before.map(n => n + 1));
}

async function changedSource(session, publisher) {
  const { page, group, originals: [a, b], ipc, history, count } = session;
  const draft = await quote(session, a, b, publisher);
  const message = '只允许从本人仍能确认的版本发布';
  await draft.body.fill(message);
  const posts = count('conversations.post');
  const writes = count(method);
  const fresh = '原信息已经改变';
  const changed = await ipc('conversations.block.edit', {
    from, conversationId: group, blockId: a.messageId, message: fresh,
  });
  assert.equal(changed.blockId, a.messageId);
  assert.equal(changed.message, fresh);
  const old = await history();
  assert.ok(old.some(row => row.messageId === a.messageId && row.message === fresh));
  const confirm = button(draft.dialog, '确认发布');
  const selected = item(page, a.messageId);
  await waitFor(async () => !await draft.dialog.isVisible() || !await confirm.isEnabled() ||
    await visibleText(selected.locator('.chat-message__bubble')) === fresh, 'updated source while composing', 20000);
  if (await confirm.isVisible() && await confirm.isEnabled()) await confirm.click();
  await delay(750);
  assert.equal(count('conversations.post'), posts);
  assert.equal(count(method), writes);
  assert.deepEqual(await history(), old);
}

async function separateReply(session) {
  const { page, group, originals: [, source], fixture: { groups }, count, history } = session;
  const chat = chatPage(page);
  const before = await history();
  await page.keyboard.press('Escape');
  await select(page, group);
  await item(page, source.messageId).locator('.chat-message__reply').click();
  await chat.locator('.chat-quote-chip').getByText(source.message, { exact: true }).first().waitFor();
  await button(chat, '取消引用').click();
  await compose(page);
  assert.equal(await chat.locator('.chat-quote-chip').count(), 0);
  assert.equal(await chat.getByText(/选择引用|选择原消息/).count(), 0);
  await select(page, groups[1]);
  await confirmSelection(page, groups[1]);
  assert.equal(await field(page).inputValue(), '');
  assert.equal(await chat.locator('.chat-quote-chip').count(), 0);
  if (await labels(page).count()) await mode(page).click();
  assert.deepEqual(await history(), before);
  assert.equal(count(method) + count('conversations.post'), 0);
}

await observedProduct('F24.02', async ({ check, block }) => {
  await writer(async session => {
    const { originals: [a, b], group, history, ipc } = session;
    const before = await history();
    const view = await ipc('conversations.get', { from, conversationId: group });
    const me = view.members.filter(member => member.memberId === from);
    const publisher = me[0]?.displayName;
    const filled = await check('action', async () => {
      assert.ok(me.length === 1 && me[0].canPublish && publisher?.trim() && view.self === from);
      assert.equal(view.title, '项目协作群');
      const draft = await quote(session, b, a, publisher);
      await checkDraft(draft, true);
      await draft.body.fill(text);
      await draft.tagInput.fill(tags);
      await onlySource(draft.dialog, b, a);
      await cancelDraft(draft);
    });
    if (!filled) {
      block('outcome', 'No verified single-message publication draft');
      block('recovery', 'Cannot restore a quote that was never selected');
      await check('recovery', () => separateReply(session));
      return;
    }
    if (!await check('recovery', () => isolation(session, before, publisher))) {
      block('outcome', 'Could not isolate both quotes');
      return;
    }
    for (const [source, other] of [[b, a], [a, b]]) {
      if (!await check('outcome', () => sendSelected(session, source, other, publisher, source === b))) {
        await check('recovery', async () => {
          await session.page.keyboard.press('Escape');
          await select(session.page, group);
          await item(session.page, source.messageId).waitFor();
          await confirmSelection(session.page, group);
        });
      }
    }
    await check('recovery', () => changedSource(session, publisher));
  });
});
