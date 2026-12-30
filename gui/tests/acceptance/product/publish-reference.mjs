/** F24.02. Distinguish quoting into a publication from replying in chat. */
import assert from 'node:assert/strict';
import { chatPage, recentConversation } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { selectedGroup } from './reader-evidence.mjs';
import { button, product } from './journey.mjs';
import { cancelDraft, checkDraft, openDraft } from './draft-dialog.mjs';
import { quoted } from './post-room.mjs';
import { compose, field, item, labels, method, mode, select, tags, text, verifySingle, writer } from './publication.mjs';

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

await product('F24.02', async ({ check, block }) => {
  await writer(async session => {
    const { page, count, originals: [a, b], fixture: { groups }, history } = session;
    const selected = item(page, b.messageId);
    const chat = chatPage(page);
    const source = button(selected, /引用到动态|发动态|引用发动态/);
    const before = await history();
    await selected.hover();
    await check('action', async () => {
      const menu = button(selected, /更多|菜单/);
      if (await menu.count()) await menu.first().click();
      assert.equal(await source.count() + await page.getByRole('menuitem', { name: /引用到动态|发动态/ }).count(), 1);
    });
    const action = await source.count() ? source : page.getByRole('menuitem', { name: /引用到动态|发动态/ });
    const canQuote = await action.count() === 1;
    if (canQuote) {
      const editor = page.getByRole('dialog').filter({ has: button(page, '确认发布') });
      const body = editor.getByRole('textbox', { name: /正文/ });
      const tagInput = editor.getByRole('textbox', { name: /标签/ });
      const filled = await check('action', async () => {
        await action.click();
        await editor.getByText(b.message, { exact: true }).waitFor();
        assert.equal(await editor.getByText(a.message, { exact: true }).count(), 0);
        assert.equal(await body.inputValue(), '');
        await body.fill(text);
        await tagInput.fill(tags);
        assert.equal(await editor.getByText(b.message, { exact: true }).count(), 1);
        await cancelDraft({ dialog: editor });
      });
      if (!filled) return;
      const isolated = await check('recovery', async () => {
        assert.deepEqual(await history(), before);
        assert.equal(count(method) + count('conversations.post'), 0);
        for (const group of [groups[1], groups[0]]) {
          await select(page, group);
          await confirmSelection(page, group);
          assert.equal(await field(page).inputValue(), '');
          assert.equal(await chat.locator('.chat-quote-chip').count(), 0);
          const draft = await openDraft(page);
          await checkDraft(draft, true);
          assert.equal(await draft.dialog.getByText(b.message, { exact: true }).count(), 0);
          await cancelDraft(draft);
          await confirmSelection(page, group);
          assert.equal(count(method) + count('conversations.post'), 0);
        }
        assert.deepEqual(await history(), before);
        assert.equal(count(method) + count('conversations.post'), 0);
      });
      if (!isolated) return;
      await check('outcome', async () => {
        await selected.hover();
        if (await source.count() === 0) await button(selected, /更多|菜单/).first().click();
        await action.click();
        await editor.getByText(b.message, { exact: true }).waitFor();
        assert.equal(await editor.getByText(a.message, { exact: true }).count(), 0);
        await checkDraft({ body, tagInput });
        await button(editor, '确认发布').click();
        await editor.waitFor({ state: 'hidden' });
        const rows = (await history()).filter(row => row.message === text);
        assert.equal(rows.length, 1);
        const [post] = rows;
        assert.equal(post.kind, 'recap');
        assert.equal(post.replyTo?.messageId, b.messageId);
        assert.deepEqual(post.tags, ['进度', '发布']);
        await verifySingle(session, { conversationId: groups[0], blockId: post.messageId });
        await quoted(page, post.messageId, b.messageId, text, b.message);
        const row = item(page, post.messageId);
        assert.equal(await row.locator('[data-quote-id]').count(), 1);
        assert.ok((await row.getByRole('article').innerText()).includes(text));
        assert.equal(count('conversations.post'), 1);
        assert.equal(count(method), 1);
      });
      return;
    } else {
      block('outcome', 'No per-message publication action. Chat reply is a separate control.');
      await page.keyboard.press('Escape');
      await selected.locator('.chat-message__reply').click();
      await chat.locator('.chat-quote-chip').getByText(b.message, { exact: true }).first().waitFor();
      await button(chat, '取消引用').click();
    }
    await check('recovery', async () => {
      await compose(page);
      assert.equal(await chat.locator('.chat-quote-chip').count(), 0);
      assert.equal(await chat.getByText(/选择引用|选择原消息/).count(), 0);
      await select(page, groups[1]);
      await confirmSelection(page, groups[1]);
      assert.equal(await field(page).inputValue(), '');
      assert.equal(await chat.locator('.chat-quote-chip').count(), 0);
      if (await labels(page).count()) await mode(page).click();
      assert.deepEqual(await history(), before);
      assert.equal(count(method), 0);
    });
    block('recovery', 'A publication with a selected source could not be cancelled');
  });
});
