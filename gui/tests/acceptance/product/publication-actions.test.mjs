import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, test, vi } from 'vitest';
import { MOBE } from '../support/home.mjs';
import { observedProduct } from './daily-result.mjs';
import { confirmationTrace } from './publication-reads.mjs';
import { verifyRetention } from './concurrent-publication.mjs';
import * as actions from './publication-actions.mjs';
import {
  canWithdraw, confirmWithdrawal, confirmsWithdrawal, menuBelongsTo, quoteEvidence, rejectedBeforeDispatch, sameAttempt,
} from './publication-actions.mjs';

afterEach(() => document.body.replaceChildren());

for (const attribute of ['data-message-id', 'data-block-key']) {
  test('only the open menu owned by the selected ' + attribute + ' may submit', () => {
    const wrapper = document.createElement('div');
    wrapper.innerHTML = '<div ' + attribute + '="source"><button aria-expanded="true" aria-controls="popup"></button>' +
      '<div id="popup"><div role="menu"><button role="menuitem">发动态</button></div></div></div>' +
      '<div ' + attribute + '="wrong"></div>';
    document.body.append(wrapper);
    const [target, other] = wrapper.children;
    const trigger = target.firstElementChild;
    const popup = target.lastElementChild;
    const tied = (key = 'source') => menuBelongsTo(trigger, { attribute, key });
    assert.equal(tied(), true);
    assert.equal(tied('wrong'), false);
    trigger.setAttribute('aria-expanded', 'false');
    assert.equal(tied(), false);
    trigger.setAttribute('aria-expanded', 'true');
    other.append(popup);
    assert.equal(tied(), false);
    document.body.append(popup);
    assert.equal(tied(), true);
    const competing = trigger.cloneNode();
    other.append(competing);
    assert.equal(tied(), false);
    competing.remove();
    assert.equal(tied(), true);
    const nested = popup.firstElementChild;
    nested.setAttribute(attribute, 'wrong');
    assert.equal(tied(), false);
    nested.removeAttribute(attribute);
    assert.equal(tied(), true);
    target.append(popup);
    other.append(popup.cloneNode(true));
    assert.equal(tied(), false);
    other.replaceChildren();
    popup.append(popup.firstElementChild.cloneNode(true));
    assert.equal(tied(), false);
    popup.replaceChildren();
    popup.setAttribute('role', 'menu');
    assert.equal(tied(), true);
  });
}

const ref = { conversationId: 'room', blockId: 'id' };
test('permission comes from the exact published item, independent of the kind of author', () => {
  for (const kind of ['agent', 'user']) {
    for (const canUnpublish of [true, false]) {
      const post = { ...ref, author: { kind }, canUnpublish };
      assert.equal(canWithdraw(ref, post), canUnpublish);
      for (const change of [{ conversationId: 'other' }, { blockId: 'other' }, { canUnpublish: 0 }, { canUnpublish: undefined }]) {
        assert.throws(() => canWithdraw(ref, { ...post, ...change }), assert.AssertionError);
      }
    }
  }
});

const params = { ...ref, published: false };
const receipt = { schemaVersion: 1, ok: true, method: 'feed.blocks.publish', dispatch: 'dispatched', result: params };

test('withdrawal requires one matching request and successful receipt with no premature writes', () => {
  const read = { params, status: 200, body: receipt };
  assert.equal(confirmsWithdrawal(ref, [read]), true);
  for (const requests of [[], [null], [read, read], [{ ...read, status: 400 }], [{ ...read, body: null }]]) {
    assert.equal(confirmsWithdrawal(ref, requests), false);
  }
  for (const change of [{ ok: false }, { dispatch: 'unknown' }, { method: 'conversations.post' }, { schemaVersion: 0 }]) {
    assert.equal(confirmsWithdrawal(ref, [{ ...read, body: { ...receipt, ...change } }]), false);
  }
  for (const change of [{ conversationId: 'other' }, { blockId: 'other' }, { published: true }, { published: null }]) {
    assert.equal(confirmsWithdrawal(ref, [{ ...read, params: { ...params, ...change } }]), false);
    assert.equal(confirmsWithdrawal(ref, [{ ...read, body: { ...receipt, result: { ...params, ...change } } }]), false);
  }
});

const post = { conversationId: 'room', message: '正文', kind: 'recap', tags: ['甲', '乙'], idempotencyKey: 'key' };
const transport = { method: 'conversations.post', schemaVersion: 1, ok: false, dispatch: 'not-dispatched', code: 'HTTP_UNSUPPORTED_MEDIA_TYPE' };

test('explicit retries keep the original key and the entire confirmed body through a non-dispatch', () => {
  assert.equal(rejectedBeforeDispatch(415, transport), true);
  for (const change of [{ code: 'INVALID_REQUEST' }, { dispatch: 'unknown' }, { ok: true }, { method: 'other' }, { schemaVersion: 2 }]) {
    assert.equal(rejectedBeforeDispatch(415, { ...transport, ...change }), false);
  }
  assert.equal(rejectedBeforeDispatch(200, transport), false);
  assert.equal(sameAttempt(post, { ...post }), true);
  for (const change of [{ idempotencyKey: undefined }, { idempotencyKey: 'key2' }, { conversationId: 'other' },
    { message: 'changed' }, { kind: 'message' }, { tags: ['乙', '甲'] }, { replyTo: 'extra' }]) {
    assert.equal(sameAttempt(post, { ...post, ...change }), false);
  }
  assert.equal(sameAttempt({}, {}), false);
});

test('a quote keeps the original block, group, author, body and tags in chat, history and feed', () => {
  const expected = { ...ref, user: 'user:me', source: 'original', excerpt: '原消息', publisher: '原作者', message: post.message, tags: post.tags };
  const row = { ...ref, messageId: ref.blockId, kind: 'recap', message: post.message, tags: post.tags,
    from: expected.user, author: expected.user, publishedBy: expected.user, published: true, replyTo: { messageId: expected.source } };
  const writer = { kind: 'user', id: expected.user };
  const sourceMessage = { messageId: 'original', authorName: '原作者', excerpt: '原消息' };
  const item = { ...ref, message: post.message, tags: post.tags, author: writer, publishedBy: writer, sourceMessage };
  assert.equal(quoteEvidence(expected, row, item), true);
  for (const value of [null, undefined, { ...sourceMessage, messageId: 'wrong' }, { ...sourceMessage, authorName: '其他成员' },
    { ...sourceMessage, excerpt: '别的消息' }]) {
    assert.equal(quoteEvidence(expected, row, { ...item, sourceMessage: value }), false);
  }
  for (const change of [{ ...ref, blockId: 'other' }, { conversationId: 'other' }, { message: '原文' }, { tags: [] }]) {
    assert.equal(quoteEvidence(expected, { ...row, ...change }, item), false);
    assert.equal(quoteEvidence(expected, row, { ...item, ...change }), false);
  }
  for (const change of [{ published: false }, { messageId: 'other' }, { kind: 'message' }, { author: 'other' },
    { replyTo: null }, { replyTo: { messageId: 'other' } }]) {
    assert.equal(quoteEvidence(expected, { ...row, ...change }, item), false);
  }
});
for (const mode of ['one', 'at prompt', 'at cancel', 'two', 'wrong post', 'no impact', 'disabled cancel', 'write during read']) {
  test('withdrawal from the original card: ' + mode, async () => {
    let opened = false;
    let confirmations = 0;
    let writes = 0;
    const page = new EventEmitter();
    page.url = () => 'https://example.test/';
    const send = () => {
      writes += 1;
      page.emit('request', {
        url: () => page.url() + 'daemon/request/feed.blocks.publish',
        method: () => 'POST',
        postDataJSON: () => mode === 'wrong post' ? { ...params, blockId: 'other' } : params,
        response: async () => ({ status: () => 200, json: async () => receipt }),
      });
    };
    const journal = [];
    const dialog = {
      filter: () => dialog,
      count: async () => Number(opened),
      waitFor: async ({ state }) => assert.equal(opened, state !== 'hidden'),
      innerText: async () => mode === 'no impact' ? '确认下架' : '下架后，动态列表将不再显示这条内容。聊天里的原文和引用仍可见。',
      getByRole: (role, { name, exact }) => {
        assert.equal(role, 'button');
        assert.ok(exact);
        return {
          isVisible: async () => opened && ['取消', '确认下架'].includes(name),
          isEnabled: async () => name !== '取消' || mode !== 'disabled cancel',
          click: async () => {
            assert.ok(opened);
            opened = false;
            journal.push(name);
            if (name === '取消') {
              if (mode === 'at cancel') send();
              return;
            }
            confirmations++;
            send();
            if (mode === 'two') send();
          },
        };
      },
    };
    page.getByRole = role => {
      assert.equal(role, 'dialog');
      return dialog;
    };
    const run = () => confirmWithdrawal({ page, count: () => writes }, ref, async () => {
      assert.ok(!opened);
      journal.push('prompt');
      opened = true;
      if (mode === 'at prompt') send();
    }, async () => {
      journal.push('read');
      if (mode === 'write during read') send();
    }, async control => {
      assert.ok(opened && await control.isVisible());
      journal.push('armed');
    });
    if (mode === 'one') {
      assert.deepEqual(await run(), { prompted: true, copy: true, cancelled: true });
      assert.deepEqual(journal, ['prompt', 'read', '取消', 'read', 'prompt', 'read', 'armed', '确认下架']);
      assert.equal(writes, 1);
    } else {
      await assert.rejects(run(), assert.AssertionError);
      if (!['wrong post', 'two'].includes(mode)) assert.equal(confirmations, 0);
    }
    assert.equal(page.listenerCount('request'), 0);
  });
}

test('leaving recap mode posts only ordinary text to that group', () => {
  const message = { conversationId: ref.conversationId, message: '说话', summary: '说话', idempotencyKey: 'm' };
  const matches = change => actions.plainMessage({ ...message, ...change }, 'room', '说话');
  assert.equal(matches({}), true);
  assert.equal(matches({ kind: 'message', tags: [] }), true);
  for (const change of [{ kind: 'recap' }, { replyTo: 'x' }, { message: '小结' }, { tags: ['草稿'] },
    { summary: '草稿' }, { published: true }, { conversationId: 'elsewhere' }]) {
    assert.equal(matches(change), false);
  }
});

test('a card read must start after the actual lost publication and return its own published target', async () => {
  const publisher = { kind: 'user', id: 'user:member' };
  const expected = { ...ref, user: publisher.id, origin: 'http://localhost:8877', message: post.message, tags: post.tags };
  const written = { ...ref, published: true, from: publisher.id };
  const lost = { method: 'feed.blocks.publish', request: { params: written },
    response: { result: { ...written, publishedBy: publisher, publishedAtMs: 123 } } };
  const entry = { ...ref, messageId: ref.blockId, message: post.message, tags: post.tags, from: publisher.id,
    author: publisher.id, publishedBy: publisher.id, kind: 'recap', published: true };
  const feed = { ...ref, message: post.message, tags: post.tags, author: publisher, publishedBy: publisher };
  function read({ method = 'conversations.history', status = 200, params = { conversationId: ref.conversationId },
    entries = [entry], result = { entries }, change, verb = 'POST', origin = expected.origin } = {}) {
    return { method: () => verb, url: () => origin + '/daemon/request/' + method, postDataJSON: () => params,
      response: async () => ({ status: () => status, json: async () => ({
        method, dispatch: 'dispatched', ok: true, schemaVersion: 1, requestId: 'id', result, ...change,
      }) }) };
  }
  const match = (change, drops = [lost]) => actions.readPublishedCard(read(change), drops, expected);
  assert.equal(await match(), true);
  const before = [];
  const pending = match({}, before);
  before.push(lost);
  assert.equal(await pending, false);
  for (const drop of [[lost, lost], [{ ...lost, method: 'conversations.post' }],
    [{ ...lost, request: { params: { ...written, blockId: 'wrong' } } }],
    [{ ...lost, response: { result: { ...lost.response.result, published: false } } }]]) {
    assert.equal(await match({}, drop), false);
  }
  for (const change of [{ method: 'else' }, { status: 502 }, { verb: 'GET' }, { origin: 'http://localhost:8878' },
    { entries: [] }, { entries: [entry, entry] }, { params: { conversationId: 'other' } }]) {
    assert.equal(await match(change), false);
  }
  for (const change of [{ method: 'else' }, { dispatch: 'unknown' }, { ok: false }, { requestId: '' }, { schemaVersion: 2 }]) {
    assert.equal(await match({ change }), false);
  }
  for (const change of [{ messageId: 'wrong' }, { blockId: 'other' }, { publishedBy: '' }, { conversationId: 'else' },
    { message: 'edited' }, { tags: [] }, { published: false }, { kind: 'message' }, { author: 'other' }, { from: 'other' }]) {
    assert.equal(await match({ entries: [{ ...entry, ...change }] }), false);
  }
  const one = { method: 'feed.blocks.get', params: ref, result: { item: feed } };
  assert.equal(await match(one), true);
  assert.equal(await match({ ...one, params: { ...ref, blockId: 'other' } }), false);
  for (const method of ['feed.blocks.list', 'feed.blocks.recover']) {
    const search = { method, params: { list: 'all' } };
    assert.equal(await match({ ...search, result: { items: [feed] } }), true);
    for (const items of [[], [feed, feed], [{ ...feed, author: { kind: 'agent', id: publisher.id } }],
      [{ ...feed, blockId: 'other' }], [{ ...feed, message: 'other' }], [{ ...feed, publishedBy: null }]]) {
      assert.equal(await match({ ...search, result: { items } }), false);
    }
  }
});

test('a clean 415 cannot silently rotate the original operation or change the confirmation body', async () => {
  const retry = patch => actions.confirmAfterRefusal({
    url: () => 'http://localhost/',
    waitForRequest: async match => {
      const request = { method: () => 'POST', url: () => 'http://localhost/daemon/request/conversations.post',
        postDataJSON: () => ({ ...post, ...patch }) };
      assert.ok(match(request));
      return request;
    },
  }, { click: async () => {} }, post);
  await retry({});
  for (const patch of [{ idempotencyKey: 'different' }, { message: 'changed' }, { idempotencyKey: null }]) {
    await assert.rejects(retry(patch), assert.AssertionError);
  }
});

const draftRef = { publisher: '小王', title: '项目协作群', blockId: 'b', conversationId: 'g.one', from: 'user:test', message: '原稿', tags: ['一', '二'] };
const written = {
  messageId: 'b', kind: 'recap', ...draftRef, author: draftRef.from, published: false, message: '改稿',
};
const conflict = field => ({ schemaVersion: 1, dispatch: 'dispatched', method: 'feed.blocks.publish', requestId: 'r',
  ok: false, code: 'INVALID_ARGUMENT', data: { reason: 'publish-confirmation-conflict', field } });
const edited = {
  history: [written], items: [], draft: {
    conversationId: 'g.one', by: '发布人 小王', audience: '可见范围 项目协作群 的群成员',
    message: draftRef.message, tags: '一, 二', notice: true, settled: true,
  },
  posts: 1, publishes: 1, response: conflict('message'), failed: false,
};
const other = {
  ...edited, response: null, failed: true,
  history: [{ ...written, message: draftRef.message, published: true, publishedBy: draftRef.from }],
  items: [{ ...draftRef, publishedBy: { kind: 'user', id: draftRef.from }, author: { kind: 'user', id: draftRef.from } }],
};

test('accept rejection after only the body or only the tags changed before dispatch', () => {
  assert.ok(actions.protectedDraft(draftRef, { message: '改稿' }, edited));
  assert.ok(actions.protectedDraft(draftRef, { tags: ['新'] }, {
    ...edited, response: conflict('tags'), history: [{ ...written, message: draftRef.message, tags: ['新'] }],
  }));
});

test('a separate successful publication cannot confirm the interrupted operation', () => {
  assert.ok(actions.protectedDraft(draftRef, null, other));
  assert.equal(actions.protectedDraft(draftRef, null, { ...other, failed: false }), false);
  assert.equal(actions.protectedDraft(draftRef, null, { ...other, response: { ok: true } }), false);
  assert.equal(actions.protectedDraft(draftRef, null, { ...other, items: [] }), false);
  assert.equal(actions.protectedDraft(draftRef, null, { ...other, items: [...other.items, ...other.items] }), false);
  for (const field of ['blockId', 'author', 'publishedBy', 'message', 'tags', 'conversationId']) {
    const items = [{ ...other.items[0], [field]: 'wrong' }];
    assert.equal(actions.protectedDraft(draftRef, null, { ...other, items }), false);
  }
});

for (const [reason, delta] of Object.entries({
  accepted: { response: { ok: true, result: { published: true } } },
  silence: { response: null }, connection: { failed: true }, empty: { response: { ok: false } },
  listed: { items: other.items }, exposed: { history: [{ ...written, published: true }] },
  reverted: { history: [{ ...written, message: draftRef.message }] },
  extra: { history: [written, { ...written, messageId: 'another', blockId: 'another' }] },
  duplicate: { history: [written, written] }, partial: { history: null }, wrong: { history: [null] },
  different: { history: [{ ...written, conversationId: 'g.two' }] },
  author: { history: [{ ...written, author: 'other' }] },
  identity: { history: [{ ...written, messageId: 'another' }] },
  original: { history: [{ ...written, replyTo: { messageId: 'other' } }] },
  tags: { history: [{ ...written, tags: ['二', '一'] }] },
})) {
  test('refuse an unverified version conflict: ' + reason, () => {
    assert.equal(actions.protectedDraft(draftRef, { message: '改稿' }, { ...edited, ...delta }), false);
  });
}

for (const [reason, delta] of Object.entries({
  duplicatePost: { posts: 2 }, repeated: { publishes: 2 }, hidden: { draft: null },
  lost: { draft: { ...edited.draft, message: '' } }, replaced: { draft: { ...edited.draft, message: '改稿' } },
  tags: { draft: { ...edited.draft, tags: '二, 一' } }, busy: { draft: { ...edited.draft, settled: false } },
  silent: { draft: { ...edited.draft, notice: false } },
})) {
  test('preserve the exact draft and avoid a second write: ' + reason, () => {
    assert.equal(actions.protectedDraft(draftRef, { message: '改稿' }, { ...edited, ...delta }), false);
    assert.equal(actions.protectedDraft(draftRef, null, { ...other, ...delta }), false);
  });
}

test('a publication observed before the first history read is not a receipt', () => {
  const result = { ok: true, entries: other.history, nextCursor: null, conversationId: draftRef.conversationId };
  const read = {
    main: true, status: 200, params: { conversationId: draftRef.conversationId, mode: 'tail' },
    body: { requestId: 'r1', method: 'conversations.history', schemaVersion: 1, dispatch: 'dispatched', ok: true, result },
  };
  const early = { ...other, beforeRead: true, publishes: 0, failed: false, read };
  assert.ok(actions.protectedDraft(draftRef, null, early));
  const verify = candidate => actions.protectedDraft(draftRef, null, { ...early, read: candidate });
  for (const bad of [
    undefined, null, { ...read, main: false }, { ...read, status: 403 }, { ...read, body: null },
    ...[{ mode: 'older' }, { conversationId: 'other' }, { cursor: 'old' }].map(patch =>
      ({ ...read, params: { ...read.params, ...patch } })),
    ...[{ requestId: '' }, { schemaVersion: 2 }, { ok: false }, { method: 'conversations.post' },
      { dispatch: 'not-dispatched' }, { result: null }].map(patch => ({ ...read, body: { ...read.body, ...patch } })),
  ]) assert.equal(verify(bad), false);
  for (const patch of [
    { ok: false }, { nextCursor: 123 }, { conversationId: 'other' }, { recordAvailable: false },
    { entries: [] }, { entries: [null] }, { entries: [...other.history, ...other.history] },
    ...['from', 'author', 'publishedBy', 'message', 'tags', 'blockId', 'messageId', 'conversationId', 'kind', 'published',
      'replyTo', 'editedAtMs'].map(field => ({ entries: [{ ...other.history[0], [field]: 'other' }] })),
  ]) assert.equal(verify({ ...read, body: { ...read.body, result: { ...result, ...patch } } }), false);
  for (const bad of [{ failed: true }, { response: {} }, { publishes: 1 }, { beforeRead: false }, { draft: null }]) {
    assert.equal(actions.protectedDraft(draftRef, null, { ...early, ...bad }), false);
  }
  assert.equal(actions.protectedDraft(draftRef, { message: '改稿' }, { ...edited, beforeRead: true }), false);
});

const job = { conversationId: draftRef.conversationId, kind: 'recap', idempotencyKey: 'op-1',
  message: draftRef.message, tags: draftRef.tags };
const publication = { conversationId: draftRef.conversationId, blockId: draftRef.blockId, published: true,
  expectedMessage: draftRef.message, expectedTags: draftRef.tags, expectedEditedAtMs: null, expectedOperationKey: 'op-1' };

test('bind the first publication to the exact post, ordered tags and unedited version', () => {
  assert.ok(actions.confirmedVersion(draftRef, job, publication));
  for (const key of Object.keys(publication)) {
    const copy = { ...publication };
    delete copy[key];
    assert.equal(actions.confirmedVersion(draftRef, job, copy), false);
  }
  for (const change of [
    { blockId: 'x' }, { conversationId: 'g.two' }, { expectedMessage: '改稿' }, { published: false },
    { expectedTags: ['二', '一'] }, { expectedEditedAtMs: 345 }, { expectedOperationKey: 'op-2' },
  ]) assert.equal(actions.confirmedVersion(draftRef, job, { ...publication, ...change }), false);
  for (const change of [
    { idempotencyKey: '' }, { kind: 'message' }, { conversationId: 'g.two' }, { message: '改稿' }, { tags: [] },
  ]) assert.equal(actions.confirmedVersion(draftRef, { ...job, ...change }, publication), false);
});

test('reject an unrelated application error, a missing reply or a purported successful result', () => {
  for (const response of [
    { ok: false, code: 'PERMISSION_DENIED' }, { ok: false, code: 'UNKNOWN' },
    { ok: false, code: 'INVALID_ARGUMENT', result: { published: true } },
  ]) assert.equal(actions.protectedDraft(draftRef, { message: '改稿' }, { ...edited, response }), false);
});

test('a restored draft needs evidence of an edit even when the text and tags match', () => {
  const restored = { ...written, message: draftRef.message, editedAtMs: 37 };
  const readback = row => actions.protectedDraft(draftRef, { restored: true }, { ...edited, response: conflict('editedAtMs'), history: [row] });
  assert.ok(readback(restored));
  for (const editedAtMs of [undefined, null, 0, -1, true, '37', 0.5]) {
    assert.equal(readback({ ...restored, editedAtMs }), false);
  }
});

test('the group post, the reply and the main-frame publish must identify the same action', () => {
  const posted = { ...job, method: 'conversations.post', ok: true, dispatch: 'dispatched', schemaVersion: 1,
    result: { conversationId: draftRef.conversationId, messageId: draftRef.blockId } };
  assert.ok(actions.confirmedPost(draftRef, job, posted));
  for (const delta of [
    { dispatch: 'not-dispatched' }, { method: 'message.send' }, { ok: false }, { schemaVersion: 2 },
    { result: { ...posted.result, conversationId: 'g.other' } }, { result: { ...posted.result, messageId: 'other' } },
  ]) assert.equal(actions.confirmedPost(draftRef, job, { ...posted, ...delta }), false);
  for (const delta of [
    { idempotencyKey: ' ' }, { idempotencyKey: 42 }, { replyTo: { messageId: 'any' } },
    { message: '改稿' }, { tags: ['一'] }, { conversationId: 'other' }, { kind: 'message' },
  ]) assert.equal(actions.confirmedPost(draftRef, { ...job, ...delta }, posted), false);
});

const packet = (method, params, result) => ({
  main: true, status: 200, params,
  body: { method, schemaVersion: 1, ok: true, dispatch: 'dispatched', result },
});
const acceptedPost = packet('conversations.post', job, { conversationId: 'g.one', messageId: 'b' });
const acceptedPublish = packet('feed.blocks.publish', publication, {
  conversationId: 'g.one', blockId: 'b', published: true, publishedBy: { kind: 'user', id: 'user:test' },
});

test('a fresh publication needs its own two matching receipts in order', () => {
  const verify = writes => actions.publishedOnce(draftRef, writes);
  assert.ok(verify([acceptedPost, acceptedPublish]));
  for (const wrong of [
    [], [acceptedPost], [acceptedPublish], [acceptedPublish, acceptedPost], [acceptedPost, acceptedPublish, acceptedPublish],
  ]) assert.equal(verify(wrong), false);
  for (const i of [0, 1]) {
    const pair = [acceptedPost, acceptedPublish];
    const entry = pair[i];
    for (const override of [
      { main: false }, { status: 404 }, { body: null }, { params: null },
      ...[{ ok: false }, { method: 'message.send' }, { dispatch: 'not-dispatched' },
        { schemaVersion: 2 }, { result: null }, { result: { ...entry.body.result, conversationId: 'g.two' } }]
        .map(body => ({ body: { ...entry.body, ...body } })),
    ]) assert.equal(verify(pair.with(i, { ...entry, ...override })), false);
  }
  for (const override of [
    { published: false }, { blockId: 'x' }, { publishedBy: { kind: 'user', id: 'other' } },
    { publishedBy: { kind: 'agent', id: draftRef.from } },
  ]) {
    const { body } = acceptedPublish;
    const result = { ...body.result, ...override };
    assert.equal(verify([acceptedPost, { ...acceptedPublish, body: { ...body, result } }]), false);
  }
});

test('retained text needs a visible failure or uncertainty explanation, not success or a spinner', () => {
  for (const value of ['发布结果还不确定，请核对群聊记录。', '小结已发到群里，未能发布到动态。', '检测到版本冲突，请核实原消息。']) {
    assert.ok(actions.verificationNotice(value));
  }
  for (const value of ['', '发布成功，请核对。', '正在核对群聊记录。', '已发布', '确认发布', '核对中', null]) {
    assert.equal(actions.verificationNotice(value), false);
  }
});

test('only the publication status may prove that a failed or ambiguous attempt was retained', () => {
  for (const value of ['无法确认是否发布成功。', '尚未确认发布成功，请核对。', '无法核实是否已经发布。']) {
    assert.ok(actions.verificationNotice(value), value);
  }
});

for (const value of [
  '动态已发布，标签冲突已解决。', '已成功发布，原稿状态不确定。', '已发布，重发失败。', '标签冲突已解决。', '无冲突。',
  '动态已发布。无法核实其他内容。', '无法确认是否发布成功。动态已发布。', '发布失败已解决，成功发布。',
  '上次发布失败，本次已发布。', '正在解决冲突。', '无法确认标签是否有效。', '未能发布，随后已确认发布。',
]) test('refuse a resolved or unrelated notice: ' + value, () => assert.equal(actions.verificationNotice(value), false));

test('argument errors and unrelated conflicts do not prove rejection of the requested draft version', () => {
  for (const code of ['INVALID_ARGUMENT', 'CONFLICT']) {
    assert.equal(actions.protectedDraft(draftRef, { message: '改稿' },
      { ...edited, response: { ok: false, code, message: 'invalid member' } }), false);
  }
});

test('a retained draft must still belong to the selected group and original publisher', () => {
  for (const change of [{ conversationId: 'g.different' }, { by: '发布人 其他成员' }, { audience: '可见范围 其他群 的群成员' }]) {
    assert.equal(actions.protectedDraft(draftRef, null, { ...other, draft: { ...other.draft, ...change } }), false);
  }
});

function visiblePublication() {
  document.body.innerHTML = '<nav aria-label="最近对话"><li data-conversation-id="g.one"><button aria-current="true">群</button></li></nav>' +
    '<section data-page="chat"><h1>项目协作群</h1></section><div role="dialog"><h2>发动态</h2>' +
    '<div class="chat-publication"><div class="chat-publication__context"><span>发布人 小王</span>' +
    '<span>可见范围 项目协作群 的群成员</span></div><textarea>原稿</textarea><input value="一, 二">' +
    '<span role="status">无法确认是否发布成功。</span></div><button>取消</button><button>确认发布</button></div>';
  for (const node of document.querySelectorAll('*')) {
    node.checkVisibility = () => !node.hidden && !node.closest('[hidden]');
    node.getBoundingClientRect = () => ({ width: 120, height: 30, left: 0, top: 0, right: 120, bottom: 30 });
    Object.defineProperty(node, 'innerText', { get: () => node.textContent });
  }
}

test('read draft and ownership together, ignoring a briefly missing or hidden dialog', () => {
  visiblePublication();
  const snapshot = actions.publicationView();
  assert.deepEqual(snapshot, {
    conversationId: 'g.one', by: '发布人 小王', audience: '可见范围 项目协作群 的群成员',
    message: '原稿', tags: '一, 二', status: '无法确认是否发布成功。', settled: true,
  });
  for (const selector of ['[role=dialog]', '[role=status]', 'input', 'textarea', 'button[aria-current]', '.chat-publication__context span']) {
    const node = document.querySelector(selector);
    node.hidden = true;
    assert.equal(actions.publicationView(), null);
    node.hidden = false;
  }
  document.querySelector('nav').remove();
  assert.equal(actions.publicationView(), null);
});


function publishedFlow() {
  const site = (functionName, columnNumber) => ({
    url: 'http://127.0.0.1:1250/assets/index.js', scriptId: 'main', functionName, lineNumber: 9, columnNumber,
  });
  const button = [site('confirm', 12), site('onClick', 16), site('dispatch', 50)];
  const stack = { callFrames: [site('post', 9), site('submit', 10), ...button] };
  const next = name => ({ callFrames: [site(name, 14), site('submit', name === 'history' ? 20 : 24)],
    parent: { callFrames: button } });
  const params = { conversationId: 'g.one', mode: 'tail', limit: 50 };
  const built = { id: 'created', main: true, params: job, status: 200, sent: 10, received: 15, finished: 16, stack };
  const read = { id: 'first', main: true, params, stack: next('history'), sent: 18, status: 200, received: 19, finished: 20 };
  const publish = { id: 'last', main: true, params: publication, sent: 23, stack: next('publish') };
  return { built, read, publish };
}

async function observeFirstRead(change, duplicate = false) {
  const { built, read, publish } = publishedFlow();
  const baseline = actions.confirmationRead(built, [read], publish).key;
  const session = new EventEmitter();
  const body = {
    requestId: 'r1', method: 'conversations.history', schemaVersion: 1, dispatch: 'dispatched', ok: true,
    result: { ok: true, entries: other.history, nextCursor: null, conversationId: draftRef.conversationId },
  };
  session.send = async name => {
    if (name === 'Page.getFrameTree') return { frameTree: { frame: { id: 'main' } } };
    if (name === 'Network.getResponseBody') return { body: JSON.stringify(body) };
  };
  const trace = await confirmationTrace({
    context: () => ({ newCDPSession: async () => session }), url: () => 'http://localhost/',
  }, true);
  const request = (method, item) => {
    const requestId = item.id;
    session.emit('Network.requestWillBeSent', {
      requestId, frameId: 'main', timestamp: item.sent, initiator: { stack: item.stack },
      request: { url: 'http://localhost/daemon/request/' + method, method: 'POST', postData: JSON.stringify(item.params) },
    });
    if (item.failed) return session.emit('Network.loadingFailed', { requestId });
    session.emit('Network.responseReceived', { requestId, timestamp: item.received, response: { status: item.status } });
    session.emit('Network.loadingFinished', { requestId, timestamp: item.finished });
  };
  request('conversations.post', built);
  request('conversations.history', { ...read, ...change });
  if (duplicate) request('conversations.history', { ...read, id: 'second' });
  return trace.observed(baseline);
}

for (const [label, change, duplicate, expected] of [
  ['attributed denial', { status: 403 }, false, 'FAIL'],
  ['attributed upstream error', { status: 503 }, false, 'FAIL'],
  ['attributed connection failure', { failed: true }, false, 'FAIL'],
  ['ambiguous confirmation', { status: 403 }, true, 'BLOCKED'],
  ['background refresh', { stack: null }, false, 'BLOCKED'],
  ['successful confirmation', {}, false, 'PASS'],
]) test('the recovery report distinguishes ' + label, async () => {
  const dir = await mkdtemp(join(tmpdir(), 'publication-result-'));
  const file = join(dir, 'result.json');
  const code = 'F24.03';
  const phases = ['action', 'outcome', 'recovery'];
  try {
    vi.stubEnv('MOBE_BIN', MOBE);
    vi.stubEnv('MOBE_PRODUCT_REQUEST', JSON.stringify({ token: 'local', sha: 'a'.repeat(40), batch: 'local', cases: { [code]: phases } }));
    vi.stubEnv('MOBE_PRODUCT_RESULTS', file);
    const read = await observeFirstRead(change, duplicate);
    await observedProduct(code, async ({ check, block }) => {
      await check('action', () => {});
      await check('outcome', () => {});
      await check('recovery', () => verifyRetention(draftRef, null, {
        ...other, beforeRead: true, publishes: 0, failed: false, read,
      }, block));
    });
    const report = JSON.parse(await readFile(file, 'utf8'));
    assert.deepEqual(report.results[code], { action: 'PASS', outcome: 'PASS', recovery: expected });
  } finally {
    vi.unstubAllEnvs();
    await rm(dir, { recursive: true, force: true });
  }
});

test('the first read needs the same confirmation as an observed post, tail and publish sequence', () => {
  const { built, read, publish } = publishedFlow();
  const evidence = actions.confirmationRead(built, [read], publish);
  assert.equal(evidence?.request, read);
  const refresh = { ...read, id: 'bg', stack: { callFrames: [{ functionName: 'reload' }] } };
  assert.equal(actions.confirmationRead(built, [{ ...refresh, sent: 11 }, refresh, read], null, evidence.key)?.request, read);
  assert.equal(actions.confirmationRead(built, [refresh], null, evidence.key), null);
  assert.equal(actions.confirmationRead(built, [read, { ...read, id: 'again' }], null, evidence.key), null);
  assert.equal(actions.confirmationRead(built, [read], null, 'different-stack'), null);
  assert.equal(actions.confirmationRead(built, [read], null, null), null);
  for (const change of [
    { stack: null }, { status: 400 }, { received: 19 }, { finished: 22 }, { main: false }, { id: null },
  ]) assert.equal(actions.confirmationRead({ ...built, ...change }, [read], publish), null);
  for (const change of [
    { stack: null }, { main: false }, { sent: 13 }, { id: 'created' }, { finished: 27 }, { status: 404 },
    { params: { ...read.params, mode: 'older' } }, { params: { ...read.params, cursor: 'c' } },
    { params: { ...read.params, conversationId: 'other' } },
  ]) assert.equal(actions.confirmationRead(built, [{ ...read, ...change }], publish), null);
  for (const change of [{ stack: null }, { main: false }, { sent: 18 }, { id: 'first' }]) {
    assert.equal(actions.confirmationRead(built, [read], { ...publish, ...change }), null);
  }
  for (const index of [0, 1]) {
    const clone = structuredClone(read);
    clone.stack.parent.callFrames[index].columnNumber++;
    assert.equal(actions.confirmationRead(built, [clone], publish), null);
  }
});

test('a hidden dialog must settle again before the retry window can prove absence of a duplicate write', async () => {
  let tick = 0;
  const expected = { ...edited.draft, status: '发布失败' };
  const snapshot = () => [0, 2, 3].includes(tick) ? null : expected;
  const attempt = extra => actions.stablePublication({
    snapshot, ref: draftRef, clock: () => tick, observe: () => { tick++; },
    checkWrites: () => assert.ok(!extra || tick < 7), windowMs: 5,
  });
  await assert.rejects(attempt(true), assert.AssertionError);
  tick = 0;
  assert.equal(await attempt(false), expected);
  assert.ok(tick >= 9);
});


for (const [reason, change] of Object.entries({
  wrongField: { data: conflict('tags').data }, wrongKey: { data: conflict('operationKey').data },
  wrongVersion: { data: conflict('editedAtMs').data }, wrongReason: { data: { reason: 'bad-input', field: 'message' } },
  extra: { data: { ...conflict('message').data, operationKey: 'secret' } }, wrongMethod: { method: 'conversations.post' },
  noRequest: { requestId: '' }, unrelatedCode: { code: 'CONFLICT' }, noAttempt: { dispatch: 'rejected' },
  noVersion: { schemaVersion: null }, success: { ok: true }, result: { result: null },
})) test('version conflict needs the exact operation and field: ' + reason, () => {
  const response = { ...edited.response, ...change };
  assert.equal(actions.protectedDraft(draftRef, { message: '改稿' }, { ...edited, response }), false);
});

test('a refresh launched by the same click is not the synchronous history call of the confirmation', () => {
  const { built, read, publish } = publishedFlow();
  const expected = actions.confirmationRead(built, [read], publish);
  const refresh = structuredClone(read);
  refresh.id = 'background';
  const [history, submit] = refresh.stack.callFrames;
  refresh.stack = {
    callFrames: [history, { ...history, functionName: 'list' }],
    parent: { callFrames: [{ ...history, functionName: 'refresh' }, submit], parent: refresh.stack.parent },
  };
  assert.equal(actions.confirmationRead(built, [refresh], publish), null);
  assert.equal(actions.confirmationRead(built, [refresh], null, expected.key), null);
  for (const sequence of [[refresh, read], [read, refresh]]) {
    assert.equal(actions.confirmationRead(built, sequence, publish)?.key, expected.key);
    assert.equal(actions.confirmationRead(built, sequence, null, expected.key)?.request, read);
  }
});

const receiptLost = {
  main: true, params: publication, status: 503,
  body: { ok: false, schemaVersion: 1, requestId: 'resp-1', method: 'feed.blocks.publish',
    code: 'DAEMON_DISCONNECTED', dispatch: 'unknown' },
};
const dropped = {
  method: 'feed.blocks.publish',
  request: { id: 'op', method: 'feed.blocks.publish', params: { ...publication, from: draftRef.from } },
  response: { id: 'op', result: { ...acceptedPublish.body.result, publishedAtMs: 109 } },
};

const forwardedPost = { method: 'conversations.post', id: 'build', params: { ...job, from: draftRef.from } };
const forwarded = [forwardedPost, dropped.request];

for (const [reason, posts] of [
  ['missing post', [dropped.request]],
  ['duplicate post', [forwardedPost, ...forwarded]],
  ['late post', [...forwarded, { ...forwardedPost, id: 'again' }]],
  ['different operation', [{ ...forwardedPost, params: { ...forwardedPost.params, idempotencyKey: 'other' } }, dropped.request]],
  ['wrong publish', [forwardedPost, { ...dropped.request, id: 'other' }]],
  ['reversed requests', [...forwarded].reverse()],
]) test('a lost response still rejects a forwarded ' + reason, () => {
  assert.equal(actions.acceptedButLost(draftRef, acceptedPost, receiptLost, [dropped], posts), false);
});

test('an accepted publication and a lost response are established independently on both sides', () => {
  const confirm = (browser = receiptLost, lost = [dropped], built = acceptedPost) =>
    actions.acceptedButLost(draftRef, built, browser, lost, forwarded);
  assert.ok(confirm());
  assert.ok(confirm(receiptLost, [{ ...dropped, request: { ...dropped.request, jsonrpc: '2.0' } }]));
  for (const change of [{ status: 200 }, { main: false }, { params: { ...publication, expectedOperationKey: 'wrong' } }]) {
    assert.equal(confirm({ ...receiptLost, ...change }), false);
  }
  for (const change of [
    { ok: true }, { requestId: '' }, { method: 'conversations.post' }, { code: 'INVALID_ARGUMENT' },
    { dispatch: 'dispatched' }, { result: {} }, { schemaVersion: 0 },
  ]) assert.equal(confirm({ ...receiptLost, body: { ...receiptLost.body, ...change } }), false);
  assert.equal(confirm(receiptLost, []), false);
  assert.equal(confirm(receiptLost, [dropped, dropped]), false);
  assert.equal(confirm(receiptLost, [dropped], { ...acceptedPost, status: 500 }), false);
  for (const change of [
    { method: 'conversations.post' }, { request: null }, { response: null },
    { request: { ...dropped.request, id: 'other' } },
    { request: { ...dropped.request, params: { ...dropped.request.params, from: 'other' } } },
    { request: { ...dropped.request, params: { ...dropped.request.params, expectedMessage: 'new' } } },
    { response: { ...dropped.response, error: {} } },
  ]) assert.equal(confirm(receiptLost, [{ ...dropped, ...change }]), false);
  for (const change of [
    { publishedBy: { kind: 'user', id: 'other' } }, { published: false }, { publishedAtMs: null },
    { conversationId: 'wrong' }, { blockId: 'other' },
  ]) {
    const response = { ...dropped.response, result: { ...dropped.response.result, ...change } };
    assert.equal(confirm(receiptLost, [{ ...dropped, response }]), false);
  }
});

test('a disconnected writer cannot assert success or failure on an unknown server result', () => {
  for (const message of ['发布结果还不确定，请核对群聊记录。再次确认会先检查原记录。', '无法确认是否发布成功。']) {
    assert.ok(actions.verificationNotice(message, true));
  }
  for (const message of [
    '小结已发到群里，未能发布到动态。再次确认只会发布原小结。', '发布失败。', '已发布。', '版本冲突。',
    '发布结果未知，发布失败。', '发布结果未知，动态已发布。', '正在发布，请稍后。',
  ]) assert.equal(actions.verificationNotice(message, true), false);
});

for (const [reason, invalid] of [
  ['early refusal', tick => tick < 4],
  ['intermediate refusal', tick => tick === 3],
  ['late refusal', tick => tick === 5],
  ['unchanged refusal', () => true],
]) test('a lost publication response requires a full verification window after ' + reason, async () => {
  let tick = 0;
  const pending = '发布结果还不确定，请核对群聊记录。再次确认会先检查原记录。';
  const refusal = '小结已发到群里，未能发布到动态。再次确认只会发布原小结。';
  const attempt = (lost, retry = false) => actions.stablePublication({
    snapshot: () => ({ ...edited.draft, status: invalid(tick) ? refusal : pending }),
    ref: draftRef, lost, clock: () => tick, observe: () => { tick++; },
    checkWrites: () => assert.ok(!retry || tick < 7), windowMs: 5,
  });
  await attempt(false);
  assert.equal(tick, 5);
  tick = 0;
  await assert.rejects(attempt(true, true), assert.AssertionError);
  tick = 0;
  await assert.rejects(attempt(true), assert.AssertionError);
});

test('only the complete original draft in the selected conversation can start or finish the observation', () => {
  const ready = { ...edited.draft, status: '无法确认是否发布成功' };
  assert.ok(actions.originalDraft(ready, draftRef, true));
  for (const change of [
    { conversationId: 'g.other' }, { by: '发布人 小张' }, { audience: '可见范围 其它群 的群成员' },
    { tags: '一' }, { message: '改稿' }, { settled: false }, { status: '动态已发布' }, { status: '发布失败' },
  ]) assert.equal(actions.originalDraft({ ...ready, ...change }, draftRef, true), false);
});

for (const [status, result] of [
  ['已发布。', 'FAIL'], ['动态已发布。', 'FAIL'], ['发布成功。', 'FAIL'], ['正在发布，请稍后。', 'PASS'],
  ['无法确认是否发布成功。', 'PASS'], ['发布结果未知，发布失败。', 'FAIL'],
]) test('an uncertain receipt retains sampled evidence after ' + status, async () => {
  let tick = 0;
  const pending = '发布结果还不确定，请核对群聊记录。';
  const observation = actions.stablePublication({
    snapshot: () => ({ ...edited.draft, status: tick === 1 ? status : pending }),
    ref: draftRef, lost: true, clock: () => tick, observe: () => { tick++; },
    checkWrites: () => {}, windowMs: 5,
  });
  if (result === 'FAIL') await assert.rejects(observation, assert.AssertionError);
  else assert.equal((await observation).status, pending);
});

for (const status of [
  '已成功发布，原稿状态不确定。', '上次发布失败，本次已发布。', '成功发布，仍需核对原稿。',
  '已发布，重发失败。', '发布失败已解决，成功发布。', '发布结果还不确定，但已成功发布。',
  '本次发布已成功。', '已确认发布失败，请核对原消息。', '发布结果未知，动态已发布。',
  '该动态已经发布。', '无法确认是否发布成功。动态已发布。',
]) {
  for (const at of [0, 2]) test('a sampled verdict persists at tick ' + at + ': ' + status, async () => {
    let tick = 0;
    const pending = '发布结果还不确定，请核对群聊记录。再次确认会先检查原记录。';
    await assert.rejects(actions.stablePublication({
      snapshot: () => ({ ...edited.draft, status: tick === at ? status : pending }),
      ref: draftRef, lost: true, checkWrites: () => {},
      clock: () => tick, observe: () => { tick++; }, windowMs: 5,
    }), assert.AssertionError);
    assert.equal(tick, at);
  });
}

for (const status of ['正在发布，请稍后。', '正在核对群聊记录。', '核对中…', '正在确认发布结果，请稍候。', '']) {
  test('a normal transition can settle into an uncertain result: ' + status, async () => {
    let tick = 0;
    const pending = '无法确认是否发布成功。';
    const state = await actions.stablePublication({
      snapshot: () => ({ ...edited.draft, status: tick === 2 ? status : pending }),
      ref: draftRef, lost: true, checkWrites: () => {},
      clock: () => tick, observe: () => { tick++; }, windowMs: 5,
    });
    assert.equal(state.status, pending);
    assert.equal(tick, 8);
  });
}
