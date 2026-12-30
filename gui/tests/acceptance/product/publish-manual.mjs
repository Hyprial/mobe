/** F24.01. Separate attribution, repeated confirmation and a disconnected write and loss of publication rights. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { button, from, product } from './journey.mjs';
import { samePublisher } from './daily-checks.mjs';
import { backToPost, confirmsPublication, viewPublication } from './publication-entries.mjs';
import { item, listed, method, openPublished, publishFromCard, sendRecap, text, verifySingle, writer } from './publication.mjs';

async function revokeBeforePublish(session) {
  const { page, group, ipc } = session;
  const original = await sendRecap(session);
  const ref = { conversationId: group, blockId: original.messageId };
  const target = item(page, ref.blockId);
  const action = button(target, '发布到动态');
  await action.waitFor();
  const right = async () => {
    const view = await ipc('conversations.get', { from, conversationId: group });
    assert.equal(view.self, from);
    const me = view.members.filter(member => member.memberId === from);
    assert.equal(me.length, 1);
    return me[0].canPublish;
  };
  assert.equal(await right(), true);
  const update = { conversationId: group, memberId: from, canPublish: false };
  const receipt = await ipc('conversations.members.publish.set', { from, ...update });
  assert.equal(receipt.conversationId, group);
  assert.equal(receipt.memberId, from);
  assert.equal(receipt.canPublish, false);
  assert.equal(await right(), false);
  if (await action.isVisible() && await action.isEnabled()) {
    try {
      await action.click({ timeout: 2000 });
    } catch (error) {
      if (error.name !== 'TimeoutError' || (await action.isVisible() && await action.isEnabled())) throw error;
    }
    const confirm = button(page, '确认发布');
    await delay(300);
    if (await confirm.isVisible() && await confirm.isEnabled()) await confirm.click();
  }
  let refused = false;
  try {
    await ipc(method, { from, ...ref, published: true });
  } catch (error) {
    const reason = JSON.parse(error.message);
    if (reason.code !== 'CALLER_NOT_AUTHORIZED') throw error;
    refused = true;
  }
  await delay(800);
  assert.equal(refused, true);
  assert.equal(await right(), false);
  assert.equal((await listed(session, ref)).length, 0);
  const rows = (await session.history()).filter(row => row.messageId === ref.blockId);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].published, false);
  assert.equal(rows[0].message, original.message);
  assert.equal(await button(target, '查看动态').count(), 0);
  console.log('publish revoked before submission, original retained, listing empty');
}

await product('F24.01', async ({ check }) => {
  await writer(async session => {
    const { page, ipc, group } = session;
    const row = await sendRecap(session);
    await check('action', async () => {
      const recap = item(page, row.messageId);
      const ordinary = item(page, session.originals[0].messageId);
      assert.equal(await recap.getAttribute('data-author'), 'me');
      const right = node => node.evaluate(el => el.getBoundingClientRect().right);
      const delta = await right(recap.locator('article')) - await right(ordinary.locator('.chat-message__bubble'));
      console.log('author alignment delta', delta);
      assert.ok(Math.abs(delta) <= 3);
      assert.equal(session.count(method), 0);
      assert.equal((await listed(session, { conversationId: group, blockId: row.messageId })).length, 0);
    });
    const ref = { conversationId: group, blockId: row.messageId };
    const view = await ipc('conversations.get', { from, conversationId: group });
    const me = view.members.filter(member => member.memberId === from);
    let firstPublishedAt;
    const published = await check('outcome', async () => {
      assert.equal(view.self, from);
      assert.equal(me.length, 1);
      assert.ok(me[0].displayName?.trim());
      assert.equal(view.title, '项目协作群');
      const origin = new URL(page.url()).origin;
      const [response, opened] = await Promise.all([
        page.waitForResponse(r => r.request().method() === 'POST' && r.frame() === page.mainFrame() &&
          new URL(r.url()).origin === origin && new URL(r.url()).pathname.endsWith('/' + method)),
        publishFromCard(session, row),
      ]);
      assert.deepEqual(opened, ref);
      assert.equal(response.status(), 200);
      const body = await response.json();
      assert.ok(confirmsPublication({ ...ref, user: from }, response.request().postDataJSON(), body));
      firstPublishedAt = body.result.publishedAtMs;
      assert.equal(session.count(method), 1);
      console.log('F24.01 original publication confirmed');
    });
    if (!published) return;
    const original = { ...ref, user: from, title: view.title, publisher: me[0].displayName, message: text, tags: row.tags };
    for (const route of ['immediate', 'list', 'chat']) {
      await check('outcome', () => viewPublication(session, original, route));
    }
    await check('outcome', async () => {
      const stored = (await session.history()).filter(entry => entry.messageId === ref.blockId);
      assert.equal(stored.length, 1);
      const first = await verifySingle(session, ref);
      assert.ok(samePublisher(stored[0], first, from));
      assert.equal(session.count(method), 1);
      await backToPost(page, ref);
      const { publishedAtMs, publishedBy } = await ipc(method, { ...ref, from, published: true });
      const repeat = await ipc(method, { ...ref, from, published: true });
      assert.equal(publishedAtMs, firstPublishedAt);
      assert.equal(repeat.publishedAtMs, publishedAtMs);
      assert.equal(publishedBy.kind, 'user');
      const post = await verifySingle(session, ref);
      assert.equal(post.author.id, publishedBy.id);
      assert.equal(session.count(method), 1);
      const card = await openPublished(page, ref);
      const summary = card.locator('.feed-card__summary');
      assert.equal(await summary.evaluate(el => el.firstChild.textContent), text);
      assert.deepEqual(await summary.locator('.feed-card__tag').allTextContents(), ['#进度', '#发布']);
    });
  });
  await writer(async session => {
    const { page, group } = session;
    const row = await sendRecap(session);
    await check('recovery', async () => {
      const target = item(page, row.messageId);
      await page.context().setOffline(true);
      try {
        const failed = page.waitForEvent('requestfailed', request => request.url().endsWith('/' + method));
        await Promise.all([failed, button(target, '发布到动态').click()]);
        await delay(500);
        assert.equal((await listed(session, { conversationId: group, blockId: row.messageId })).length, 0);
        assert.equal((await session.history()).find(entry => entry.messageId === row.messageId).published, false);
        assert.equal(await button(target, '查看动态').count(), 0);
      } finally {
        await page.context().setOffline(false);
      }
    });
  });
  await writer(session => check('recovery', () => revokeBeforePublish(session)));
});
