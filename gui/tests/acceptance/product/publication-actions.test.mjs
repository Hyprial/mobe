import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import * as actions from './publication-actions.mjs';
import { afterEach, test } from 'vitest';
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
