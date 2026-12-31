/** F24.03. Keep the current two-step control separate from the one-confirmation requirement. */
import assert from 'node:assert/strict';
import { chatPage } from '../support/browser.mjs';
import { delay, waitFor } from '../support/home.mjs';
import { checkDraft, openDraft } from './draft-dialog.mjs';
import { plainMessage, readPublishedCard, rejectedBeforeDispatch, sameAttempt } from './publication-actions.mjs';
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
  assert.equal(await dialog.locator('blockquote, [data-quote-id]').count(), 0);
  await checkDraft(draft, true);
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
  assert.equal(await card.locator('[data-quote-id]').count(), 0);
  await card.getByRole('article').filter({ hasText: text }).waitFor();
  await button(card, '查看动态').waitFor();
  return row.messageId;
}

async function confirmAfterLoss(session, confirm, matches) {
  const { page, proxy } = session;
  let observed = false;
  let unreadable = 0;
  const observe = request => {
    matches(request, proxy.dropped).then(match => {
      if (match) observed = true;
    }).catch(() => { unreadable += 1; });
  };
  page.on('request', observe);
  try {
    await confirm.click();
    await waitFor(() => proxy.dropped.length === 1, 'lost receipt', 8000);
    await waitFor(() => observed, 'original same-group record read after loss', 8000);
  } finally {
    page.off('request', observe);
    console.log('original record before retry', { observed, unreadable });
  }
}

async function rejectedRetry({ page, proxy, count }, draft, confirm, first) {
  const endpoint = new URL('/daemon/request/conversations.post', page.url()).href;
  const deny = route => route.continue({ headers: { ...route.request().headers(), 'content-type': 'text/plain' } });
  await page.route(endpoint, deny, { times: 1 });
  try {
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === endpoint && r.request().method() === 'POST'),
      confirm.click(),
    ]);
    const body = await response.json();
    assert.ok(rejectedBeforeDispatch(response.status(), body));
    const attempt = response.request().postDataJSON();
    if (first) assert.ok(sameAttempt(first, attempt));
    await waitFor(() => confirm.isEnabled(), 'confirmation available after explicit rejection');
    await checkDraft(draft);
    assert.ok(await draft.dialog.isVisible());
    assert.equal(count(method), 0);
    assert.equal(proxy.posts.filter(row => row.method === 'conversations.post').length, first ? 1 : 0);
    console.log('direct publication refused before dispatch', { afterLoss: !!first });
    return attempt;
  } finally {
    await page.unroute(endpoint, deny);
  }
}

await product('F24.03', async ({ check, block }) => {
  let available = false;
  await writer(async session => {
    const { page, history } = session;
    const chat = chatPage(page);
    const start = button(chat, '发动态');
    const ordinary = '普通聊天单独发送';
    await check('action', async () => {
      const recap = page.getByRole('textbox', { name: '小结标签', exact: true });
      await mode(page).click();
      await recap.waitFor();
      await field(page).fill('保留未发送的小结');
      await recap.fill('草稿');
      await mode(page).click();
      await recap.waitFor({ state: 'hidden' });
      assert.ok(await field(page).isEditable());
      assert.notEqual(await field(page).getAttribute('placeholder'), '写一条小结…');
      assert.equal(await mode(page).getAttribute('aria-pressed'), 'false');
      assert.equal(session.count('conversations.post') + session.count(method), 0);
    });
    await check('action', async () => {
      await field(page).fill(ordinary);
      const [submission] = await Promise.all([
        page.waitForResponse(r => r.request().method() === 'POST' && r.url().endsWith('/conversations.post')),
        submit(page).click(),
      ]);
      assert.equal(submission.status(), 200);
      assert.ok(plainMessage(submission.request().postDataJSON(), session.group, ordinary));
      const result = await submission.json();
      assert.ok(result.ok && result.method === 'conversations.post' && result.dispatch === 'dispatched');
      const sent = result.result;
      assert.ok(sent?.messageId && sent.conversationId === session.group);
      await item(page, sent.messageId).getByText(ordinary, { exact: true }).first().waitFor();
      const written = (await history()).filter(row => row.message === ordinary);
      assert.equal(written.length, 1);
      assert.equal(written[0].kind, 'message');
      assert.equal(session.count('conversations.post'), 1);
      assert.equal(written[0].messageId, sent.messageId);
      assert.equal(written[0].conversationId, session.group);
      assert.ok(!written[0].replyTo && !written[0].published && !written[0].tags?.length);
      assert.equal((await history()).filter(row => row.message === '保留未发送的小结').length, 0);
      assert.equal(session.count(method), 0);
    });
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
      const target = { ...ref, user: from, message: text, tags: ['进度', '发布'], origin: new URL(page.url()).origin };
      await confirmAfterLoss(session, button(recap, '发布到动态'), (request, dropped) =>
        readPublishedCard(request, dropped, target));
      await delay(1300);
      await verifySingle(session, ref);
      if (await button(recap, '发布到动态').isVisible()) await button(recap, '发布到动态').click();
      await button(recap, '查看动态').waitFor();
      await verifySingle(session, ref);
      assert.equal((await session.history()).filter(r => r.message === text).length, 1);
      assert.equal(await mode(page).count(), 1);
      assert.equal(session.count(method), 1);
      assert.equal(proxy.dropped.length, 1);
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
      const attempt = await rejectedRetry(session, draft, confirm);
      assert.ok(attempt.idempotencyKey && attempt.conversationId === session.group);
      await delay(1800);
      assert.equal(count('conversations.post'), 1);
      assert.equal(count(method), 0);
      assert.equal((await session.history()).filter(row => row.message === text).length, 0);
      await checkDraft(draft);
      const [request] = await Promise.all([
        page.waitForRequest(r => r.method() === 'POST' && r.url().endsWith('/conversations.post')),
        confirm.click(),
      ]);
      const retry = request.postDataJSON();
      assert.ok(retry.idempotencyKey && sameAttempt({ ...attempt, idempotencyKey: retry.idempotencyKey }, retry));
      await draft.dialog.waitFor({ state: 'hidden' });
      await verifyDirect(session);
      assert.equal(proxy.posts.filter(row => row.method === 'conversations.post').length, 1);
      assert.equal(count('conversations.post'), 2);
      assert.equal(count(method), 1);
      console.log('first confirmation refused before dispatch', { sameKey: attempt.idempotencyKey === retry.idempotencyKey });
    });
  }, { throughProxy: true, dropMethod: null, env: { MOBE_USER_ID: undefined } });
  for (const reject of [false, true]) await writer(async session => {
    const { page, proxy, count } = session;
    await check('recovery', async () => {
      const draft = await fillPublication(session);
      const confirm = button(draft.dialog, '确认发布');
      const attempts = [];
      const endpoint = new URL('/daemon/request/conversations.post', page.url()).href;
      page.on('request', request => {
        if (request.method() === 'POST' && request.url() === endpoint) attempts.push(request.postDataJSON());
      });
      await confirmAfterLoss(session, confirm, (request, dropped) =>
        readOriginalPost(request, dropped, session.group, from));
      const original = proxy.dropped[0].response.result?.messageId;
      assert.ok(original);
      const posts = () => proxy.posts.filter(r => r.method === 'conversations.post');
      await delay(1800);
      assert.equal(posts().length, 1);
      assert.equal(count(method), 0);
      await checkDraft(draft);
      assert.equal(attempts.length, 1);
      if (reject) await rejectedRetry(session, draft, confirm, attempts[0]);
      assert.equal(attempts.length, reject ? 2 : 1);
      await confirm.click();
      await draft.dialog.waitFor({ state: 'hidden' });
      const stored = (await session.history()).filter(row => row.message === text);
      console.log('direct publication readback after lost receipt', {
        reject, attempts: attempts.length, forwarded: posts().length, sameKey: attempts.every(row => sameAttempt(attempts[0], row)),
        stored: stored.length, original: stored.some(row => row.messageId === original), published: stored.filter(row => row.published).length,
      });
      assert.equal(await verifyDirect(session), original);
      assert.equal(count(method), 1);
      assert.equal(posts().length, 2);
      assert.equal(attempts.length, reject ? 3 : 2);
      assert.ok(attempts.every(row => sameAttempt(attempts[0], row)));
      const keys = posts().map(row => row.params.idempotencyKey);
      assert.equal(keys[0], attempts[0].idempotencyKey);
      assert.ok(keys[0] && keys[0] === keys[1]);
      console.log('direct publication after lost receipt', { manualRetry: true, sameKey: true, stored: 1 });
    });
  }, { throughProxy: true, dropMethod: 'conversations.post', env: { MOBE_USER_ID: undefined } });
});
