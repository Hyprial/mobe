import assert from 'node:assert/strict';
import { test } from 'vitest';
import { emptyEvidence, memberSource, readerCard, readerPage, readerStatus, recoverySequence, withdrawnForReader } from './member-feed.mjs';

const target = { org: 'group-a', conversationId: 'g.1', blockId: 'r1', title: '一起核对', message: '本周进展', author: 'user:writer' };
const by = { id: target.author, kind: 'user', displayName: '甲' };
const post = { org: target.org, conversationId: target.conversationId, blockId: target.blockId, message: target.message,
  ref: 'ref1', tags: [], conversationKind: 'group', conversationTitle: target.title, author: by, publishedBy: by, canUnpublish: false };
const row = { messageId: 'r1', conversationId: 'g.1', message: post.message, kind: 'recap', published: true, from: by.id, blockId: 'r1', author: by.id, publishedBy: by.id };
const label = { title: target.title, message: target.message, publisher: by.displayName, key: 'g.1/r1', count: 1 };

test('member history, both views and the single group block have the same identity', () => {
  assert.equal(memberSource(target, post, post, [row]), true);
  const home = { ...post, org: null };
  assert.equal(memberSource({ ...target, org: null }, home, home, [row]), false);
  assert.equal(memberSource(target, home, home, [row]), false);
  assert.equal(memberSource({ ...target, org: null }, post, home, [row]), false);
  assert.equal(memberSource(target, post, { ...post, author: { ...by, displayName: '乙' } }, [row]), false);
  for (const change of [{ org: 'group-b' }, { conversationId: 'g.2' }, { blockId: 'r2' }, { message: '同名' },
    { ref: 'ref2' }, { ref: '' }, { conversationKind: 'direct' }, { conversationTitle: '其他' },
    { author: { ...by, kind: 'agent' } }, { author: { ...by, id: 'user:reader' } },
    { publishedBy: { ...by, id: 'user:reader' } }, { author: { ...by, displayName: '' } }]) {
    assert.equal(memberSource(target, post, { ...post, ...change }, [row]), false);
    assert.equal(memberSource(target, { ...post, ...change }, post, [row]), false);
  }
  for (const change of [{ messageId: 'r2' }, { conversationId: 'g.2' }, { message: '' }, { from: 'user:other' },
    { published: false }, { kind: 'message' }, { blockId: 'other' }, { author: 'user:other' }, { publishedBy: 'user:other' }]) assert.equal(memberSource(target, post, post, [{ ...row, ...change }]), false);
  assert.equal(memberSource(target, post, post, [row, row]), false);
  assert.equal(memberSource(target, post, post, []), false);
});

test('a regular group member cannot withdraw even when both reads grant the same wrong permission', () => {
  const manager = { ...post, canUnpublish: true };
  assert.equal(memberSource(target, manager, manager, [row]), false);
  assert.equal(memberSource(target, manager, manager, [row], true), true);
  assert.equal(memberSource(target, post, post, [row], true), false);
  assert.equal(memberSource(target, manager, post, [row]), false);
  assert.equal(memberSource(target, post, { ...post, canUnpublish: undefined }, [row]), false);
});

test('a duplicate, wrong author, wrong source, wrong body or same ID in another group cannot satisfy either route', () => {
  assert.equal(readerCard(post, label), true);
  for (const change of [{ title: '错群' }, { title: '' }, { message: '本周进展补充' }, { publisher: '甲乙' },
    { key: 'g.2/r1' }, { key: 'g.1/r2' }, { count: 2 }, { publisher: null }, { message: null }]) {
    assert.equal(readerCard(post, { ...label, ...change }), false);
  }
});

test('the recovery hint must agree with the list receipt, with a readable target still required separately', () => {
  const labels = { complete: '', syncing: '正在同步动态…', partial: '部分动态尚未同步', unpaired: '当前仅显示本机动态。' };
  for (const [expected, label] of Object.entries(labels)) {
    for (const [status, shown] of Object.entries(labels)) {
      assert.equal(readerStatus(expected, shown), status === expected);
    }
    assert.equal(readerStatus(expected, label + '错误'), false);
  }
  assert.equal(readerStatus('unknown', ''), false);
});

for (const method of ['feed.blocks.get', 'feed.blocks.recover', 'feed.blocks.list']) {
  test('reader receipt requires valid delivery, source and scope for ' + method, () => {
    const get = method === 'feed.blocks.get';
    const direct = { conversationId: post.conversationId, blockId: post.blockId };
    const params = { org: target.org, ...(get ? direct : {}) };
    const envelope = { ok: true, schemaVersion: 1, method, dispatch: 'dispatched' };
    const page = (entry = post, meta = {}, query = params) => ({
      status: 200, params: query, method, body: { ...envelope, result: get ? { item: entry } : {
        items: [entry], ...(method === 'feed.blocks.recover' ? { state: 'unpaired' } : {}),
      }, ...meta },
    });
    assert.ok(readerPage(target, post, page()));
    for (const change of [{ ok: false }, { method: 'wrong' }, { schemaVersion: 0 }, { dispatch: 'unknown' }, { result: {} }]) {
      assert.equal(readerPage(target, post, page(post, change)), false);
    }
    for (const change of [{ canUnpublish: true }, { canUnpublish: null }, { ref: 'stale' }, { org: null }, { blockId: 'other' }, { conversationId: 'other' },
      { author: { ...by, displayName: '其他人' } }, { publishedBy: { ...by, kind: 'agent' } }]) {
      assert.equal(readerPage(target, post, page({ ...post, ...change })), false);
    }
    const wrong = [{ org: undefined }, { org: 'other' }, { conversationId: 'other' }, { blockId: 'other' }];
    if (!get) wrong.push({ tag: '不相关' }, { cursor: 'next' }, { list: 'liked' });
    for (const change of wrong) assert.equal(readerPage(target, post, page(post, {}, { ...params, ...change })), false);
    if (method === 'feed.blocks.recover') for (const state of ['syncing', undefined, 'unknown']) {
      assert.equal(readerPage(target, post, page(post, { result: { items: [post], state } })), false);
    }
  });
}
test('empty reader distinguishes complete, limited to this machine and partial recovery with an actionable retry', () => {
  const labels = { complete: '', partial: '部分动态尚未同步', unpaired: '当前仅显示本机动态。' };
  for (const [state, label] of Object.entries(labels)) {
    const body = { method: 'feed.blocks.recover', schemaVersion: 1, dispatch: 'dispatched', ok: true, result: { state, items: [] } };
    const read = { status: 200, params: { org: target.org, limit: 20 }, body };
    const shown = { count: 0, label, retry: Number(state !== 'complete'), empty: Number(state === 'complete') };
    assert.equal(emptyEvidence(read, shown, target.org), true);
    assert.equal(emptyEvidence({ ...read, params: { limit: 20 } }, shown, target.org), false);
    for (const change of [{ count: 1 }, { label: label ? '' : labels.partial }, { retry: 1 - shown.retry }, { empty: 1 - shown.empty }]) {
      assert.equal(emptyEvidence(read, { ...shown, ...change }, target.org), false);
    }
    for (const change of [{ status: 500 }, { params: { tag: 'design' } }, { params: { org: 'another' } },
      { body: { ...body, ok: false } }, { body: { ...body, dispatch: 'unknown' } },
      { body: { ...body, result: { state, items: [post] } } }, { body: { ...body, result: { state: 'syncing', items: [] } } }]) {
      assert.equal(emptyEvidence({ ...read, ...change }, shown, target.org), false);
    }
  }
});
test('withdrawal requires a retained original group message and no remaining feed access', () => {
  const original = { ...row, published: false };
  const view = { rows: [original], listed: [], detail: undefined, missing: true };
  assert.equal(withdrawnForReader(target, view), true);
  for (const change of [{ rows: [row] }, { rows: [] }, { rows: [original, original] }, { listed: [post] },
    { detail: post }, { missing: false }, { rows: [{ ...original, message: '' }] }, { rows: [{ ...original, from: 'other' }] }]) {
    assert.equal(withdrawnForReader(target, { ...view, ...change }), false);
  }
});
test('empty list may be scoped only to the current reader organization', () => {
  const body = { method: 'feed.blocks.recover', schemaVersion: 1, dispatch: 'dispatched', ok: true,
    result: { state: 'unpaired', items: [] } };
  const read = { status: 200, params: { org: 'current', limit: 20 }, body };
  const shown = { label: '当前仅显示本机动态。', count: 0, empty: 0, retry: 1 };
  assert.equal(emptyEvidence(read, shown, 'current'), true);
  assert.equal(emptyEvidence(read, shown, 'other'), false);
  assert.equal(emptyEvidence(read, shown), false);
});

const recovery = (state, ticket, query = {}, items = []) => {
  const method = 'feed.blocks.recover';
  return { method, params: { org: target.org, limit: 20, ...query }, status: 200,
    body: { ok: true, schemaVersion: 1, dispatch: 'dispatched', method, result: { state, ticket, items } } };
};

test('an independent group refresh after an empty terminal page starts its own recovery', () => {
  const empty = read => emptyEvidence(read, { count: 0, empty: 0, retry: 1, label: '当前仅显示本机动态。' }, target.org);
  const first = recovery('unpaired', 'local');
  const later = recovery('unpaired', 'local');
  assert.ok(recoverySequence([first, later], target.org, empty));
  const syncing = recovery('syncing', 't');
  const done = recovery('unpaired', 't', { ticket: 't' });
  assert.ok(recoverySequence([first, syncing, done, later], target.org, empty));
  for (const invalid of [[], [null], [done], [syncing], [syncing, later], [first, done],
    [syncing, { ...done, params: { ...done.params, ticket: 'other' } }],
    [syncing, recovery('unpaired', 'other', { ticket: 't' })],
    [recovery('syncing', 't', { org: 'other' }), done], [recovery('syncing', ''), later],
    [recovery('unpaired', 'local', { list: 'liked' }), later], [recovery('unpaired', 'local', {}, [post]), later],
    [{ ...first, status: 500 }, later], [{ ...first, body: { ...first.body, dispatch: 'unknown' } }, later]]) {
    assert.equal(recoverySequence(invalid, target.org, empty), false);
  }
});

test('a correct refreshed member page cannot compensate for an earlier missing or wrong post', () => {
  const match = read => readerPage(target, post, read);
  const valid = recovery('partial', 't1', {}, [post]);
  const later = recovery('complete', 't2', {}, [post]);
  assert.ok(recoverySequence([valid, later], target.org, match));
  for (const items of [[], [post, post], [{ ...post, ref: 'old' }], [{ ...post, tags: ['错误'] }],
    [{ ...post, tags: undefined }]]) {
    assert.equal(recoverySequence([recovery('partial', 't1', {}, items), later], target.org, match), false);
  }
});
