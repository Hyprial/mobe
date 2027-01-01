/** Check one operation under an independent edit or publication in the same group. */
import assert from 'node:assert/strict';
import { delay, waitFor } from '../support/home.mjs';
import { button, from } from './journey.mjs';
import {
  acceptedButLost, confirmedPost, confirmedVersion, protectedDraft, publicationView, publishedOnce,
  originalDraft, retainedOutcome, stablePublication, verificationNotice,
} from './publication-actions.mjs';
import { confirmationTrace } from './publication-reads.mjs';
import { method, text, writer } from './publication.mjs';

const post = 'conversations.post';
async function recaps(session) {
  const rows = await session.history();
  assert.ok(Array.isArray(rows) && rows.every(row => row?.messageId));
  return rows.filter(row => row.kind === 'recap');
}

async function intervene(session, delta, ref) {
  const { group: conversationId, ipc } = session;
  const rows = await recaps(session);
  assert.equal(rows.length, 1);
  const [row] = rows;
  assert.equal(row.messageId, ref.blockId);
  assert.equal(row.blockId, ref.blockId);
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
}

async function browserReceipt(page, request) {
  const response = await request.response();
  return { main: request.frame() === page.mainFrame(), params: request.postDataJSON(),
    status: response?.status(), body: await response?.json().catch(() => null) };
}

export async function publishConfirmed(session, dialog) {
  const { page, group } = session;
  const trace = await confirmationTrace(page);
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
    return trace.reference(...results);
  } finally {
    page.off('request', collect);
    await trace.stop();
  }
}

async function challenge(session, dialog, delta) {
  const { page } = session;
  const url = name => new URL('/daemon/request/' + name, page.url()).href;
  const endpoint = url(method);
  const posts = [];
  const collect = request => {
    if (request.method() === 'POST' && request.url() === url(post)) posts.push(request);
  };
  page.on('request', collect);
  let pending;
  let released = false;
  const hold = route => {
    if (pending) return route.abort();
    pending = route;
  };
  await page.route(endpoint, hold);
  try {
    await button(dialog, '确认发布').click();
    await waitFor(() => pending, 'competing update window', 8500);
    assert.equal(posts.length, 1);
    const built = await browserReceipt(page, posts[0]);
    const ref = { ...original(session), blockId: built.body?.result?.messageId };
    assert.ok(built.main && built.status === 200 && ref.blockId && confirmedPost(ref, built.params, built.body));
    const write = pending.request();
    assert.ok(write.frame() === page.mainFrame());
    assert.ok(confirmedVersion(ref, built.params, write.postDataJSON()));
    await intervene(session, delta, ref);
    if (delta) await pending.continue();
    else await pending.abort('connectionfailed');
    released = true;
    const response = await write.response();
    const failed = Boolean(write.failure());
    const body = response && await response.json().catch(() => null);
    console.log('confirmation after independent change', {
      change: delta ? Object.keys(delta)[0] : 'published', failed, status: response?.status(),
      code: body?.code, reason: body?.data?.reason, field: body?.data?.field,
    });
    if (delta) assert.equal(response?.status(), 400);
    return { ref, response: body, failed };
  } finally {
    if (pending && !released) await pending.abort();
    await page.unroute(endpoint, hold);
    page.off('request', collect);
  }
}

function original(session) {
  return { from, conversationId: session.group, message: text, tags: ['进度', '发布'] };
}

async function afterAcceptance(session, draft) {
  const { page, proxy } = session;
  const endpoints = [post, method].map(name => new URL('/daemon/request/' + name, page.url()).href);
  const requests = [];
  const record = request => {
    if (request.method() === 'POST' && endpoints.includes(request.url())) requests.push(request);
  };
  page.on('request', record);
  try {
    await button(draft.dialog, '确认发布').click();
    await waitFor(() => proxy.dropped.length, 'a real publication response to withhold', 8500);
    assert.deepEqual(requests.map(request => request.url()), endpoints);
    const [built, write] = await Promise.all(requests.map(request => browserReceipt(page, request)));
    const ref = { ...original(session), blockId: built.body?.result?.messageId };
    const { dropped, posts: forwarded } = proxy;
    assert.ok(ref.blockId && acceptedButLost(ref, built, write, dropped, forwarded));
    console.log('confirmed server publication, receipt withheld', {
      upstream: dropped[0].response.result.published, status: write.status, dispatch: write.body.dispatch,
    });
    return { ref, lost: { built, write, dropped, forwarded } };
  } finally {
    page.off('request', record);
  }
}

async function retained(session, draft, delta, baseline, block, beforeRead) {
  const { page, count } = session;
  const trace = beforeRead && await confirmationTrace(page, true);
  let attempt;
  const checkWrites = () => {
    assert.equal(count(post), 1);
    assert.equal(count(method), beforeRead ? 0 : 1);
    if (attempt.lost) {
      const { built, write, dropped, forwarded } = attempt.lost;
      assert.ok(acceptedButLost(attempt.ref, built, write, dropped, forwarded));
    }
  };
  try {
    if (beforeRead) {
      await button(draft.dialog, '确认发布').click();
      const ref = await trace.intervene(original(session), row => intervene(session, null, row));
      attempt = { ref, response: null, failed: false };
    } else if (session.proxy) attempt = await afterAcceptance(session, draft);
    else attempt = await challenge(session, draft.dialog, delta);
    const ref = { ...attempt.ref, publisher: draft.publisher, title: draft.title };
    const lost = Boolean(attempt.lost);
    let prior;
    const snapshot = async () => {
      const view = await page.evaluate(publicationView);
      if (lost) {
        const state = !view ? 'absent' : originalDraft(view, ref, true) ? 'pending' :
          originalDraft(view, ref, false) ? 'explicit-failure' : 'unverified';
        if (prior !== state) console.log('draft after withheld receipt', state);
        prior = state;
      }
      return view;
    };
    await stablePublication({
      snapshot, ref, lost, checkWrites,
      clock: () => performance.now(), observe: () => delay(100), windowMs: 8500,
    });
    const history = await recaps(session);
    const { items } = await session.ipc('feed.blocks.list', { from, list: 'all', limit: 20 });
    const read = beforeRead ? await trace.observed(baseline) : null;
    const final = await snapshot();
    checkWrites();
    assert.ok(originalDraft(final, ref, lost));
    const posts = count(post);
    const publishes = count(method);
    console.log('original publication outcome', {
      beforeRead, readStatus: read?.status, posts, publishes, retained: !!final, notice: verificationNotice(final.status),
      recaps: history.length, published: history[0]?.published, listed: items?.length,
    });
    const evidence = {
      ...attempt, beforeRead, posts, publishes, history, items, read,
      draft: { ...final, notice: verificationNotice(final.status, lost) },
    };
    verifyRetention(ref, delta, evidence, block);
  } finally {
    if (trace) await trace.stop();
  }
}

export function verifyRetention(ref, delta, evidence, block) {
  if (evidence.beforeRead && !evidence.read) {
    assert.ok(retainedOutcome(ref, delta, evidence));
    return block('recovery', 'Unable to distinguish this confirmation read from a background refresh');
  }
  assert.ok(protectedDraft(ref, delta, evidence));
}

export async function concurrentPublication(check, fillPublication, block, baseline) {
  for (const [delta, beforeRead] of [
    [{ message: '另一操作改写的正文' }, false], [{ tags: ['另一标签'] }, false],
    [{ restored: true }, false], [null, false], [null, true],
  ]) {
    await writer(session => check(delta ? 'outcome' : 'recovery', async () => {
      const draft = await fillPublication(session);
      await retained(session, draft, delta, baseline, block, beforeRead);
    }));
  }
  await writer(session => check('recovery', async () => {
    const draft = await fillPublication(session);
    await retained(session, draft, null, baseline, block, false);
  }), { throughProxy: true, dropMethod: method, env: { MOBE_USER_ID: undefined } });
}
