import assert from 'node:assert/strict';
import { test } from 'vitest';
import { confirmsEntry, confirmsPublication } from './publication-entries.mjs';
import { publishFromCard } from './publication.mjs';

const ref = { conversationId: 'group', blockId: 'original' };
const user = { kind: 'user', id: 'user:author' };
const post = { ...ref, author: user, publishedBy: user, message: 'report', tags: ['progress'] };
const original = { ...ref, user: user.id, message: post.message, tags: post.tags };
const page = (items, state = 'unpaired') => ({
  method: 'feed.blocks.recover', params: {}, status: 200, body: { ok: true, result: { state, items } },
});
const detail = { method: 'feed.blocks.get', params: ref, status: 200, body: { ok: true, result: { item: post } } };
const gone = { ...detail, body: { ok: false, error: { code: 'BLOCK_NOT_FOUND' } } };
const local = { local: true, partial: false, missing: false };

test('the first click leaves all verification reads to the actual three GUI entries', async () => {
  let submitted = 0;
  const page = {
    locator: () => page,
    getByRole: (_, { name }) => ({
      click: async () => { assert.equal(name, '发布到动态'); submitted += 1; },
      isVisible: async () => false,
      waitFor: async () => assert.equal(name, '查看动态'),
    }),
  };
  const reject = () => assert.fail('a runner read before opening the post can prime it');
  const session = { page, group: ref.conversationId, ipc: reject, history: reject };
  assert.deepEqual(await publishFromCard(session, { messageId: ref.blockId }), ref);
  assert.equal(submitted, 1);
});

test('the publication response binds the actual card, publisher and original timestamp', () => {
  const params = { ...ref, published: true };
  const result = { ...params, publishedBy: user, publishedAtMs: 42 };
  const accepted = (request, receipt) => confirmsPublication(original, request, receipt);
  const body = { ok: true, result };
  assert.ok(accepted(params, body));
  for (const field of [{ blockId: 'other' }, { conversationId: 'other' }, { published: false }]) {
    assert.ok(!accepted({ ...params, ...field }, body));
    assert.ok(!accepted(params, { ...body, result: { ...result, ...field } }));
  }
  for (const field of [{ publishedBy: null }, { publishedBy: { ...user, id: 'other' } },
    { publishedBy: { ...user, kind: 'agent' } }, { publishedAtMs: null }]) {
    assert.ok(!accepted(params, { ...body, result: { ...result, ...field } }));
  }
  assert.ok(!accepted(params, { ...body, ok: false }));
});

for (const route of ['immediate', 'list', 'chat']) {
  test(route + ' requires the same post in a successful read and a clear local-only hint', () => {
    assert.ok(confirmsEntry(original, route, [page([post])], local));
    assert.ok(!confirmsEntry(original, route, [page([post])], { ...local, local: false }));
    assert.ok(!confirmsEntry(original, route, [page([post])], { ...local, missing: true }));
    assert.ok(!confirmsEntry(original, route, [page([])], local));
  });
  test(route + ' retains a missing or denied read even if the post subsequently appears', () => {
    assert.ok(!confirmsEntry(original, route, [gone, gone, page([post])], local));
    assert.ok(!confirmsEntry(original, route, [page([post]), gone], local));
    assert.ok(!confirmsEntry(original, route, [{ ...detail, status: 403 }, page([post])], local));
    assert.ok(!confirmsEntry(original, route, [{ ...gone, body: { ok: false, code: 'CONVERSATION_NOT_MEMBER' } }, detail], local));
  });
}

test('a pinned detail cannot fill in for the ordinary list', () => {
  assert.ok(confirmsEntry(original, 'immediate', [page([]), detail], local));
  assert.ok(confirmsEntry(original, 'chat', [page([]), detail], local));
  assert.ok(!confirmsEntry(original, 'list', [page([]), detail], local));
  assert.ok(!confirmsEntry(original, 'chat', [{ ...detail, params: { ...ref, blockId: 'other' } }], local));
});

test('only a terminal page can confirm the result of recovery', () => {
  const syncing = page([post], 'syncing');
  const partial = page([post], 'partial');
  assert.ok(!confirmsEntry(original, 'list', [syncing], local));
  assert.ok(!confirmsEntry(original, 'list', [syncing, partial], local));
  assert.ok(confirmsEntry(original, 'list', [syncing, partial], { ...local, local: false, partial: true }));
  assert.ok(confirmsEntry(original, 'list', [syncing, page([post], 'complete')], { ...local, local: false }));
  assert.ok(!confirmsEntry(original, 'list', [page([post]), page([])], local));
});

test('a later list read cannot cancel the local-only or partial recovery hint', () => {
  const list = { ...page([post]), method: 'feed.blocks.list' };
  for (const state of ['unpaired', 'partial', 'syncing']) {
    assert.ok(!confirmsEntry(original, 'list', [page([post], state), list], { ...local, local: false }));
  }
  assert.ok(!confirmsEntry(original, 'list', [page([post])], { ...local, partial: true }));
  assert.ok(!confirmsEntry(original, 'list', [page([post], 'complete')], local));
});

for (const [description, items] of Object.entries({
  'another group': [{ ...post, conversationId: 'other' }],
  'a different post with identical text': [{ ...post, blockId: 'other' }],
  'duplicate entries': [post, post],
  'wrong author': [{ ...post, author: { ...user, id: 'user:other' } }],
  'an Agent instead of the publisher': [{ ...post, publishedBy: { ...user, kind: 'agent' } }],
  'missing publisher': [{ ...post, publishedBy: undefined }],
  'changed text': [{ ...post, message: 'changed' }],
  'changed tags': [{ ...post, tags: ['test'] }],
})) {
  test('rejects ' + description, () => {
    assert.equal(confirmsEntry(original, 'list', [page(items)], local), false);
  });
}

test('empty, malformed and unsettled responses cannot confirm an entry', () => {
  for (const reads of [[], [null], [page([post]), null], [page(null)], [page([post], 'other')], [{}]]) {
    assert.equal(confirmsEntry(original, 'list', reads, local), false);
  }
});

test('the ordinary list can contain another post with the same text or a matching id in another group', () => {
  const sameText = { ...post, blockId: 'second' };
  const otherGroup = { ...post, conversationId: 'other' };
  assert.ok(confirmsEntry(original, 'list', [page([sameText, otherGroup, post])], local));
});

const complete = { ...local, local: false };
for (const method of ['feed.blocks.list', 'feed.blocks.recover']) {
  const first = items => ({ ...page(items, 'complete'), method, params: method === 'feed.blocks.list' ? { list: 'all' } : {} });
  const good = first([post]);
  const entries = reads => confirmsEntry(original, 'list', reads, complete);
  for (const [kind, items] of Object.entries({
    empty: [],
    wrongGroup: [{ ...post, conversationId: 'other' }],
    wrongId: [{ ...post, blockId: 'other' }],
  })) {
    test(method + ' retains a completed first-page miss (' + kind + ') before a refresh', () => {
      const miss = first(items);
      assert.equal(entries([miss, good]), false);
      assert.equal(entries([good, miss, good]), false);
      assert.equal(entries([good, miss]), false);
      assert.equal(entries([miss, detail]), false);
      for (const route of ['immediate', 'chat']) {
        assert.equal(confirmsEntry(original, route, [miss, detail], complete), true);
      }
    });
  }
  test(method + ' distinguishes ordinary first pages from pagination and filtering', () => {
    const scoped = [{ cursor: 'next' }, { tag: 'progress' }, { conversationId: ref.conversationId }];
    if (method === 'feed.blocks.list') scoped.push({ list: 'liked' }, { list: 'saved' });
    for (const params of scoped) {
      assert.equal(entries([{ ...good, params }]), false);
      assert.equal(entries([good, { ...first([]), params }]), true);
      assert.equal(entries([first([]), { ...good, params }]), false);
    }
    assert.equal(entries([good, good]), true);
    assert.equal(entries([first([{ ...post, blockId: 'other' }, post])]), true);
  });
}

test('a ticket can complete a syncing first page but cannot repair a completed miss', () => {
  const pending = page([], 'syncing');
  const recovered = { ...page([post], 'complete'), params: { ticket: 'recovery' } };
  assert.ok(confirmsEntry(original, 'list', [pending, recovered], complete));
  assert.ok(!confirmsEntry(original, 'list', [page([], 'complete'), recovered], complete));
  assert.ok(!confirmsEntry(original, 'list', [page([]), page([post])], local));
});

test('the receipt item in a targeted read must be the original post', () => {
  const wrong = { ...detail, body: { ok: true, result: { item: { ...post, blockId: 'different' } } } };
  assert.ok(!confirmsEntry(original, 'chat', [page([post]), wrong], local));
});
