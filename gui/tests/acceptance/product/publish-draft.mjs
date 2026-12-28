/** F24.06. Only the session is evicted, the operator remains the same. */
import assert from 'node:assert/strict';
import { evictGuiSession, returnToForeground } from '../support/browser.mjs';
import { delay } from '../support/home.mjs';
import { sharedPost } from './shared-post.mjs';
import { product } from './journey.mjs';
import { compose, field, item, labels, method, mode, select, submit, tags, text, writer } from './publication.mjs';

async function restored(page) {
  assert.equal(await mode(page).getAttribute('aria-pressed'), 'true');
  assert.equal(await field(page).inputValue(), text);
  assert.equal(await labels(page).inputValue(), tags);
}

await product('F24.06', async ({ check, block }) => {
  await writer(async ({ page, fixture: { groups }, count, history, originals, initialSession }) => {
    const before = await history();
    await check('action', async () => {
      await compose(page);
      await mode(page).click();
      await mode(page).click();
      await restored(page);
      await select(page, groups[1]);
      await page.getByRole('heading', { name: '其他测试群', exact: true }).waitFor();
      assert.equal(await field(page).inputValue(), '');
      assert.equal(await labels(page).count(), 0);
      await select(page, groups[0]);
      await item(page, originals[0].messageId).waitFor();
      await restored(page);
    });
    await check('outcome', async () => {
      const origin = new URL(page.url()).origin;
      const session = await initialSession;
      await delay(700);
      await evictGuiSession(page, origin, session);
      const next = page.waitForResponse(r => r.url() === origin + '/daemon/session' && r.ok());
      await returnToForeground(page);
      assert.notEqual((await (await next).json()).generation, session.generation);
      await restored(page);
      assert.deepEqual(await history(), before);
      assert.equal(count('conversations.post') + count(method), 0);
      const [response] = await Promise.all([
        page.waitForResponse(r => r.url().endsWith('/conversations.post')),
        submit(page).click(),
      ]);
      assert.equal(response.status(), 200);
      const { result } = await response.json();
      assert.equal(result.conversationId, groups[0]);
      await item(page, result.messageId).getByText(text, { exact: true }).waitFor();
      assert.equal((await history()).filter(r => r.message === text).length, 1);
      assert.equal(count('conversations.post'), 1);
      assert.equal(await field(page).inputValue(), '');
      await mode(page).click();
      assert.equal(await labels(page).inputValue(), '');
    });
  });
  const result = await sharedPost({ draft: true });
  if (result.stage !== 'group-draft') {
    block('recovery', 'Two independent accounts must open the same group before checking loss of access');
    return;
  }
  await check('recovery', async () => assert.equal(result.verified, true));
});
