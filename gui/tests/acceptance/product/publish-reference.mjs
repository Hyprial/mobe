/** F24.02. Distinguish quoting into a publication from replying in chat. */
import assert from 'node:assert/strict';
import { chatPage } from '../support/browser.mjs';
import { button, product } from './journey.mjs';
import { compose, field, item, labels, method, mode, select, text, writer } from './publication.mjs';

await product('F24.02', async ({ check, block }) => {
  await writer(async ({ page, count, originals: [a, b], fixture: { groups }, history }) => {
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
      await check('outcome', async () => {
        await action.click();
        const editor = page.getByRole('dialog');
        await editor.getByText(b.message, { exact: true }).waitFor();
        assert.equal(await editor.getByText(a.message, { exact: true }).count(), 0);
        const body = editor.getByRole('textbox').first();
        assert.equal(await body.inputValue(), '');
        await body.fill(text);
        assert.equal(await editor.getByText(b.message, { exact: true }).count(), 1);
        await button(editor, '取消').click();
      });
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
      assert.equal(await field(page).inputValue(), '');
      assert.equal(await chat.locator('.chat-quote-chip').count(), 0);
      if (await labels(page).count()) await mode(page).click();
      assert.deepEqual(await history(), before);
      assert.equal(count(method), 0);
    });
    if (!canQuote) block('recovery', 'A publication with a selected source could not be cancelled');
  });
});
