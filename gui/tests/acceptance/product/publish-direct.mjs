/** F24.03. Keep the current two-step control separate from the one-confirmation requirement. */
import assert from 'node:assert/strict';
import { chatPage } from '../support/browser.mjs';
import { delay, waitFor } from '../support/home.mjs';
import { checkDraft, openDraft } from './draft-dialog.mjs';
import { matchesPublication, readOriginalPost, samePublisher, visibleText } from './daily-checks.mjs';
import { button, from, product } from './journey.mjs';
import {
  field, item, method, mode, publish, sendRecap, submit, tags, text, verifySingle, writer,
} from './publication.mjs';

async function fillPublication({ page, ipc, group }) {
  const view = await ipc('conversations.get', { from, conversationId: group });
  assert.equal(view.conversationId, group);
  assert.equal(view.title, '项目协作群');
  assert.equal(view.self, from);
  const members = view.members.filter(member => member.memberId === from);
  assert.equal(members.length, 1);
  const publisher = members[0];
  assert.equal(publisher.canPublish, true);
  assert.ok(publisher.displayName?.trim());
  const draft = await openDraft(page);
  const { dialog, body, tagInput } = draft;
  await body.fill(text);
  await tagInput.fill(tags);
  const by = await visibleText(dialog.getByText(/^发布人/));
  const audience = await visibleText(dialog.getByText(/^可见范围/));
  assert.ok(matchesPublication(by, audience, publisher.displayName, view.title));
  return draft;
}

async function verifyDirect(session) {
  const rows = (await session.history()).filter(row => row.message === text);
  assert.equal(rows.length, 1);
  const [row] = rows;
  assert.equal(row.kind, 'recap');
  assert.ok(!row.replyTo);
  assert.deepEqual(row.tags, ['进度', '发布']);
  const ref = { conversationId: session.group, blockId: row.messageId };
  const post = await verifySingle(session, ref);
  assert.equal(row.conversationId, session.group);
  assert.equal(row.blockId, ref.blockId);
  assert.ok(samePublisher(row, post, from));
  assert.equal(post.conversationTitle, '项目协作群');
  assert.equal(post.message, text);
  assert.deepEqual(post.tags, row.tags);
  const card = item(session.page, row.messageId);
  await card.getByRole('article').filter({ hasText: text }).waitFor();
  await button(card, '查看动态').waitFor();
  return row.messageId;
}

await product('F24.03', async ({ check, block }) => {
  let available = false;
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
    available = direct;
    const before = session.count('conversations.post');
    await check('action', async () => {
      assert.ok(direct);
      const { dialog } = await fillPublication(session);
      assert.equal(session.count('conversations.post'), before);
      assert.equal(session.count(method), 0);
      await button(dialog, '确认发布').click();
      await dialog.waitFor({ state: 'hidden' });
    });
    await check('outcome', async () => {
      if (!direct) {
        const row = await sendRecap(session);
        console.log('published immediately after recap', row.published);
        await verifySingle(session, await publish(session, row));
      } else {
        await verifyDirect(session);
        assert.equal(session.count('conversations.post'), before + 1);
        assert.equal(session.count(method), 1);
      }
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
  if (!available) {
    block('recovery', 'Direct publication unavailable. A published recap only verifies the separate card flow.');
    return;
  }
  await writer(async session => {
    const { page, proxy, count } = session;
    await check('recovery', async () => {
      const draft = await fillPublication(session);
      const confirm = button(draft.dialog, '确认发布');
      let observed = false;
      let unreadable = 0;
      const observe = request => {
        readOriginalPost(request, proxy.dropped, session.group, from).then(match => {
          if (match) observed = true;
        }).catch(() => { unreadable += 1; });
      };
      page.on('request', observe);
      try {
        await confirm.click();
        await waitFor(() => proxy.dropped.length === 1, 'lost post receipt', 8000);
        await waitFor(() => observed, 'original message in same-group history after lost receipt', 8000);
      } finally {
        page.off('request', observe);
        console.log('original history before retry', { observed, unreadable });
      }
      const original = proxy.dropped[0].response.result?.messageId;
      assert.ok(original);
      const posts = () => proxy.posts.filter(r => r.method === 'conversations.post');
      await delay(1800);
      assert.equal(posts().length, 1);
      assert.equal(count(method), 0);
      await checkDraft(draft);
      await confirm.click();
      await draft.dialog.waitFor({ state: 'hidden' });
      assert.equal(await verifyDirect(session), original);
      assert.equal(count(method), 1);
      assert.equal(posts().length, 2);
      const keys = posts().map(row => row.params.idempotencyKey);
      assert.ok(keys[0] && keys[0] === keys[1]);
      console.log('direct publication after lost receipt', { observed, manualRetry: true, sameKey: true, stored: 1 });
    });
  }, { throughProxy: true, dropMethod: 'conversations.post', env: { MOBE_USER_ID: undefined } });
});
