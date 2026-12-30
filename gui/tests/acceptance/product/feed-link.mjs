/** F25.08. One link, two browser permissions and a navigation through a real chat message. */
import assert from 'node:assert/strict';
import { chatPage } from '../support/browser.mjs';
import { delay } from '../support/home.mjs';
import { verifyReader } from './shared-post.mjs';
import { button, product } from './journey.mjs';
import { room } from './post-room.mjs';
import { field, submit } from './publication.mjs';

await product('F25.08', async ({ check, block }) => {
  await room(async ({ page, cards: [card], posts: [ref], chat }) => {
    const origin = new URL(page.url()).origin;
    const expected = 'mobe://feed/' + ref.conversationId + '/' + ref.blockId;
    const share = button(card, /^分享/);
    const dialog = page.getByRole('dialog');
    await page.context().grantPermissions(['clipboard-read', 'clipboard-write'], { origin });
    await check('action', async () => {
      await share.click();
      await delay(400);
      if (await dialog.isVisible()) await button(dialog, '复制链接').click();
      const matched = await page.evaluate(async url => (await navigator.clipboard.readText()) === url, expected);
      assert.ok(matched);
      if (await dialog.isVisible()) await button(dialog, '关闭分享').click();
    });
    await check('outcome', async () => {
      await chat();
      await field(page).fill('查看 ' + expected);
      const [sent] = await Promise.all([
        page.waitForResponse(r => r.url().endsWith('/conversations.post')),
        submit(page).click(),
      ]);
      assert.equal(sent.status(), 200);
      const [resolved] = await Promise.all([
        page.waitForResponse(r => r.url().endsWith('/feed.blocks.ref.resolve')),
        button(chatPage(page), expected).first().click(),
      ]);
      assert.equal(resolved.status(), 200);
      await card.and(page.locator('.feed-card--target')).waitFor();
    });
    await check('recovery', async () => {
      const context = page.context();
      try {
        await context.clearPermissions();
        await context.grantPermissions([], { origin });
        const denied = await page.evaluate(async () => {
          try {
            await navigator.clipboard.writeText('isolation probe');
            return false;
          } catch (error) {
            return error.name === 'NotAllowedError';
          }
        });
        if (!denied) {
          block('recovery', 'Clipboard was writable despite the permission request');
          return;
        }
        await share.click();
        const fallback = dialog.getByLabel('分享链接', { exact: true });
        await fallback.waitFor();
        assert.equal(await fallback.inputValue(), expected);
        await fallback.selectText();
        assert.ok(await fallback.evaluate(node => node.selectionStart === 0 && node.selectionEnd === node.value.length));
      } finally {
        await context.clearPermissions();
      }
    });
  });
  await verifyReader('link', check, block);
});
