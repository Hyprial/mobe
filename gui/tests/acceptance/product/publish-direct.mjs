/** F24.03. Keep the current two-step control separate from the one-confirmation requirement. */
import assert from 'node:assert/strict';
import { chatPage } from '../support/browser.mjs';
import { delay, waitFor } from '../support/home.mjs';
import { button, product } from './journey.mjs';
import { field, item, method, mode, publish, sendRecap, submit, text, verifySingle, writer } from './publication.mjs';

await product('F24.03', async ({ check }) => {
  await writer(async session => {
    const { page, history } = session;
    const chat = chatPage(page);
    const start = button(chat, '发动态');
    const ordinary = '普通聊天单独发送';
    await field(page).fill(ordinary);
    const [submission] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith('/conversations.post')),
      submit(page).click(),
    ]);
    assert.equal(submission.status(), 200);
    const sent = (await submission.json()).result;
    await item(page, sent.messageId).getByText(ordinary, { exact: true }).first().waitFor();
    const written = (await history()).filter(row => row.message === ordinary);
    assert.equal(written.length, 1);
    assert.notEqual(written[0].kind, 'recap');
    const direct = await start.isVisible();
    await check('action', async () => {
      assert.ok(direct);
      await start.click();
      const dialog = page.getByRole('dialog');
      await dialog.getByText('项目协作群', { exact: false }).first().waitFor();
      await dialog.getByText(/发布人/).first().waitFor();
      await dialog.getByText(/可见范围/).first().waitFor();
      await dialog.getByRole('textbox').first().fill(text);
      await button(dialog, '确认发布').click();
      await dialog.waitFor({ state: 'hidden' });
    });
    await check('outcome', async () => {
      let ref;
      if (!direct) {
        const row = await sendRecap(session);
        console.log('published immediately after recap', row.published);
        ref = await publish(session, row);
      } else {
        const rows = (await history()).filter(row => row.message === text);
        assert.equal(rows.length, 1);
        ref = { conversationId: session.group, blockId: rows[0].messageId };
      }
      await verifySingle(session, ref);
      assert.equal((await history()).filter(row => row.message === text).length, 1);
      assert.equal((await history()).filter(row => row.message === ordinary).length, 1);
      assert.ok(direct, 'two-step publication is not direct');
    });
  });
  await writer(async session => {
    const { page, group, proxy } = session;
    await check('recovery', async () => {
      const row = await sendRecap(session);
      const recap = item(page, row.messageId);
      const ref = { conversationId: group, blockId: row.messageId };
      await button(recap, '发布到动态').click();
      await waitFor(async () => proxy.dropped.length === 1 && proxy.dropped[0].response.result?.published === true, 'isolated publication committed', 6000);
      await delay(1300);
      const pos = proxy.posts.findIndex(r => r.method === method);
      const queried = proxy.posts.slice(pos + 1).some(r => ['conversations.history', 'feed.blocks.get', 'feed.blocks.list'].includes(r.method));
      console.log('publication read after lost response', queried);
      await verifySingle(session, ref);
      if (await button(recap, '发布到动态').isVisible()) await button(recap, '发布到动态').click();
      await button(recap, '查看动态').waitFor();
      await verifySingle(session, ref);
      assert.equal((await session.history()).filter(r => r.message === text).length, 1);
      assert.equal(await mode(page).count(), 1);
      assert.equal(session.count(method), 1);
      assert.ok(queried);
    });
  }, { throughProxy: true, dropMethod: method, env: { MOBE_USER_ID: undefined } });
});
