/** Check one operation under an independent edit or publication in the same group. */
import assert from 'node:assert/strict';
import { delay, waitFor } from '../support/home.mjs';
import { button, from } from './journey.mjs';
import { confirmedPost, confirmedVersion, protectedDraft, publishedOnce, verificationNotice } from './publication-actions.mjs';
import { method, text, writer } from './publication.mjs';

const post = 'conversations.post';
async function recaps(session) {
  const rows = await session.history();
  assert.ok(Array.isArray(rows) && rows.every(row => row?.messageId));
  return rows.filter(row => row.kind === 'recap');
}

async function intervene(session, delta) {
  const { group: conversationId, ipc } = session;
  const rows = await recaps(session);
  assert.equal(rows.length, 1);
  const [row] = rows;
  assert.ok(row.messageId && row.author === from && row.from === from && row.conversationId === conversationId);
  assert.equal(row.message, text);
  assert.equal(row.published, false);
  assert.deepEqual(row.tags, ['进度', '发布']);
  const target = { from, conversationId, blockId: row.messageId };
  assert.ok(!row.replyTo && row.editedAtMs == null);
  if (delta) {
    const edit = async update => {
      const change = await ipc('conversations.block.edit', { ...target, ...update });
      assert.equal(change?.blockId, row.messageId);
      assert.equal(change.conversationId, conversationId);
      assert.equal(change.message, update.message ?? text);
      assert.deepEqual(change.tags, update.tags ?? row.tags);
      assert.ok(Number.isSafeInteger(change.editedAtMs) && change.editedAtMs > 0);
    };
    if (delta.restored) {
      await edit({ message: '暂时的另一版本' });
      await edit({ message: text });
    } else await edit(delta);
  } else {
    const change = await ipc(method, { ...target, published: true });
    assert.equal(change?.blockId, row.messageId);
    assert.equal(change.conversationId, conversationId);
    assert.equal(change.published, true);
  }
  return { ...target, message: text, tags: row.tags };
}

async function browserReceipt(page, request) {
  const response = await request.response();
  return { main: request.frame() === page.mainFrame(), params: request.postDataJSON(),
    status: response?.status(), body: await response?.json().catch(() => null) };
}

export async function publishConfirmed(session, dialog) {
  const { page, group } = session;
  const writes = [];
  const urls = [post, method].map(name => new URL('/daemon/request/' + name, page.url()).href);
  const collect = request => {
    if (request.method() === 'POST' && urls.includes(request.url())) writes.push(request);
  };
  page.on('request', collect);
  try {
    await button(dialog, '确认发布').click();
    await dialog.waitFor({ state: 'hidden' });
    const results = await Promise.all(writes.map(request => browserReceipt(page, request)));
    const rows = await recaps(session);
    assert.equal(writes.length, results.length);
    assert.ok(rows.length === 1 && rows[0].messageId);
    const ref = { from, conversationId: group, blockId: rows[0].messageId, message: text, tags: ['进度', '发布'] };
    assert.ok(publishedOnce(ref, results));
  } finally {
    page.off('request', collect);
  }
}

async function challenge(session, dialog, delta, beforeRead) {
  const { page, group } = session;
  const url = name => new URL('/daemon/request/' + name, page.url()).href;
  const endpoint = url(beforeRead ? 'conversations.history' : method);
  const posts = [];
  const collect = request => {
    if (request.method() === 'POST' && request.url() === url(post)) posts.push(request);
  };
  page.on('request', collect);
  let pending;
  let firstRead;
  const hold = route => {
    const request = route.request();
    if (request.method() !== 'POST' || request.postDataJSON().conversationId !== group ||
      beforeRead && !posts.length) return route.continue();
    if (beforeRead) {
      if (request.postDataJSON().mode === 'tail') firstRead ??= request;
      pending ??= intervene(session, delta);
      return pending.then(() => route.continue(), () => route.abort());
    }
    if (pending) return route.abort();
    pending = route;
  };
  await page.route(endpoint, hold);
  let released = false;
  try {
    await button(dialog, '确认发布').click();
    await waitFor(() => pending, 'competing update window', 8500);
    const ref = beforeRead ? await pending : await intervene(session, delta);
    assert.equal(posts.length, 1);
    const request = posts[0];
    assert.ok(request.frame() === page.mainFrame());
    const first = await request.response();
    const receipt = await first?.json();
    assert.ok(first?.status() === 200 && confirmedPost(ref, request.postDataJSON(), receipt));
    if (beforeRead) {
      await waitFor(() => firstRead, 'first tail after sending the group post', 8500);
      const read = await browserReceipt(page, firstRead);
      return { ref, response: null, failed: false, read };
    }
    const write = pending.request();
    assert.ok(write.frame() === page.mainFrame());
    const bound = confirmedVersion(ref, request.postDataJSON(), write.postDataJSON());
    if (delta) await pending.continue();
    else await pending.abort('connectionfailed');
    released = true;
    const response = await write.response();
    const failed = Boolean(write.failure());
    const body = response && await response.json();
    console.log('confirmation after independent change', {
      change: delta ? Object.keys(delta)[0] : 'published', bound, failed, status: response?.status(), code: body?.code,
    });
    assert.ok(bound);
    if (delta) assert.ok(response?.status() >= 400 && response.status() < 500 &&
      body?.method === method && body.dispatch === 'dispatched' && body.schemaVersion === 1);
    return { ref, response: body, failed };
  } finally {
    if (pending && !beforeRead && !released) await pending.abort();
    await page.unroute(endpoint, hold);
    page.off('request', collect);
  }
}

async function preserved(draft) {
  if (!await draft.dialog.isVisible()) return null;
  const status = draft.dialog.getByRole('status');
  const notice = await status.count() === 1 && await status.isVisible() &&
    verificationNotice(await status.innerText());
  return { message: await draft.body.inputValue(), tags: await draft.tagInput.inputValue(),
    notice, settled: await button(draft.dialog, '取消').isEnabled() };
}

export async function concurrentPublication(check, fillPublication) {
  for (const [delta, beforeRead] of [
    [{ message: '另一操作改写的正文' }, false], [{ tags: ['另一标签'] }, false],
    [{ restored: true }, false], [null, false], [null, true],
  ]) {
    await writer(session => check(delta ? 'outcome' : 'recovery', async () => {
      const draft = await fillPublication(session);
      const { ref, response, failed, read } = await challenge(session, draft.dialog, delta, beforeRead);
      await waitFor(async () => {
        const state = await preserved(draft);
        return !state || state.settled && state.notice;
      }, 'the original publication to settle', 8500);
      await delay(500);
      const history = await recaps(session);
      const { items } = await session.ipc('feed.blocks.list', { from, list: 'all', limit: 20 });
      const retained = await preserved(draft);
      const posts = session.count(post);
      const publishes = session.count(method);
      console.log('original publication outcome', {
        beforeRead, readStatus: read?.status, posts, publishes, retained: !!retained, notice: retained?.notice,
        recaps: history.length, published: history[0]?.published, listed: items?.length,
      });
      assert.ok(protectedDraft(ref, delta, {
        beforeRead, posts, publishes, history, items, draft: retained, response, failed, read,
      }));
    }));
  }
}
