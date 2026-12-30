import assert from 'node:assert/strict';
import test from 'node:test';
import { launchBrowser } from '../support/browser.mjs';
import { verifyOldWindow } from './group-old-window.mjs';

test('a ready directory and a removal notice cannot hide an editable old group window', async () => {
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage({ serviceWorkers: 'block' });
    await page.route('**/*', route => route.abort());
    page.setDefaultTimeout(5_000);
    const frame = '<div data-recents="ready">其他对话</div><section data-page="chat" data-chat-kind="group">';
    const closed = frame + '<div class="group-departure"><p>你已被移出该群</p></div>';
    const box = page.getByRole('textbox', { name: '发消息' });
    await page.setContent(closed + '</section>');
    await verifyOldWindow(page, box, 'old-group');
    await page.setContent(frame + '<div class="group-departure"><p>已退出群聊</p></div></section>');
    await verifyOldWindow(page, box, 'old-group', { departed: true });

    for (const disabled of [true, false]) {
      await page.setContent(closed + '<textarea aria-label="发消息"></textarea>'
        + `<button ${disabled ? 'disabled' : ''}>发送</button></section>`);
      const send = page.getByRole('button', { name: '发送' });
      await send.evaluate(button => button.addEventListener('click', () => {
        button.dataset.attempt = button.previousElementSibling.value;
      }));
      await assert.rejects(verifyOldWindow(page, box, 'old-group'), /重连后原群输入框仍可编辑/);
      assert.equal(await send.getAttribute('data-attempt'), disabled ? null : '重连后旧群探针');
    }
  } finally {
    await browser.close();
  }
});
