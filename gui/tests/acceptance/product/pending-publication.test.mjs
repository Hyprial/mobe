import assert from 'node:assert/strict';
import { afterEach, test } from 'vitest';
import { crossesConfirmation, freshList, observeRemoval, previousList } from './pending-publication.mjs';

const user = { id: 'user:author', kind: 'user', displayName: '甲' };
const source = { author: user, publishedBy: user, org: null, conversationKind: 'group', conversationTitle: '群',
  canUnpublish: true, conversationId: 'group' };
const first = { ...source, blockId: 'first', message: '首帖', tags: ['进度'], ref: 'g/1' };
const second = { ...source, blockId: 'second', message: '其他', tags: ['设计'], ref: 'g/2' };
const method = 'feed.blocks.recover';
const one = { ...first, canUnpublish: true };
const two = { ...second, canUnpublish: true };
const response = { ok: true, schemaVersion: 1, dispatch: 'dispatched', method,
  result: { state: 'unpaired', items: [two, one] } };

test('a delayed page is evidence only when the original group and both distinct posts arrived', () => {
  const usable = (body, params = { limit: 20 }) => previousList([first, second], params, body);
  assert.equal(usable(response), true);
  for (const state of ['complete', 'partial']) {
    assert.equal(usable({ ...response, result: { ...response.result, state } }), true);
  }
  for (const change of [{ ok: false }, { dispatch: 'unknown' }, { method: 'feed.blocks.get' },
    { schemaVersion: 2 }, { result: undefined }, { result: { state: 'syncing', items: [one, two] } }]) {
    assert.equal(usable({ ...response, ...change }), false);
  }
  for (const items of [[], [one], [two, two], [one, two, two], [two, { ...one, conversationId: 'elsewhere' }],
    [two, { ...one, canUnpublish: false }]]) {
    assert.equal(usable({ ...response, result: { ...response.result, items } }), false);
  }
  for (const params of [{ blockId: first.blockId }, { cursor: 'later' }, { tag: 't' }, { conversationId: 'group' }]) {
    assert.equal(usable(response, params), false);
  }
});

for (const change of [{ author: { ...user, id: 'another' } }, { publishedBy: { ...user, kind: 'agent' } },
  { org: 'other' }, { message: '不同正文' }, { tags: [] }, { ref: 'stale' }, { conversationTitle: 'other' }]) {
  test('both delayed and fresh reads preserve ' + Object.keys(change)[0], () => {
    const changed = { ...second, ...change };
    const extra = { ...first, blockId: 'new', message: '下一帖', tags: [], ref: 'g/3' };
    const withItems = items => ({ ...response, result: { ...response.result, items } });
    assert.equal(previousList([first, second], {}, withItems([one, changed])), false);
    assert.equal(freshList([first, second], extra, withItems([extra, changed])), false);
  });
}

test('unrelated filters and organization cannot restore a personal list', () => {
  for (const query of [{ org: 'another' }, { list: 'saved' }, { list: 'liked' }]) {
    assert.equal(previousList([first, second], query, response), false);
  }
});

afterEach(() => document.body.replaceChildren());

for (const type of ['unrelated', 'transient', 'list replaced', 'key changed']) {
  test('late feed read ' + type, () => {
    const feed = document.createElement('div');
    feed.dataset.page = 'feed';
    const other = document.createElement('article');
    other.dataset.blockKey = 'group/second';
    feed.append(other);
    document.body.append(feed);
    const watch = observeRemoval('group/first');
    const row = document.createElement('article');
    row.dataset.blockKey = type === 'unrelated' ? 'elsewhere/first' : 'group/first';
    if (type === 'key changed') {
      other.dataset.blockKey = 'group/first';
      other.dataset.blockKey = 'group/second';
    } else if (type === 'list replaced') {
      const replacement = feed.cloneNode(true);
      replacement.append(row);
      feed.replaceWith(replacement);
      replacement.replaceWith(feed);
    } else {
      feed.prepend(row);
      row.remove();
    }
    assert.equal(watch.stop(), type !== 'unrelated');
  });
}
test('ignoring a stale response cannot stop accepting valid new data for this group', () => {
  const extra = { ...first, blockId: 'new', message: '新的小结', tags: [], ref: 'g/3' };
  const fresh = { ...response, result: { state: 'unpaired', items: [two, extra] } };
  assert.equal(freshList([first, second], extra, fresh), true);
  assert.equal(freshList([first, second], extra, response), false);
  for (const items of [[one, two, extra], [extra], [extra, extra], [two, { ...extra, message: '错误' }],
    [two, { ...extra, conversationId: 'other' }], [one, extra]]) {
    assert.equal(freshList([first, second], extra, { ...fresh, result: { ...fresh.result, items } }), false);
  }
  for (const change of [{ method: 'feed.blocks.list' }, { dispatch: 'unknown' }, { ok: false }]) {
    assert.equal(freshList([first, second], extra, { ...fresh, ...change }), false);
  }
});

for (const kind of ['cancelled', 'finished']) {
  test('a stale response ' + kind + ' must span the trusted final confirmation', () => {
    const confirmed = [5];
    const completion = at => kind === 'finished' ? { kind, received: at, at: 1 } : { kind, at };
    assert.equal(crossesConfirmation(confirmed, completion(5.1)), true);
    for (const at of [undefined, NaN, 1, 4.99, 5]) {
      assert.equal(crossesConfirmation(confirmed, completion(at)), false);
    }
    if (kind === 'finished') {
      assert.equal(crossesConfirmation(confirmed, { kind, at: 9 }), false);
      assert.equal(crossesConfirmation(confirmed, { kind, at: 9, received: 3 }), false);
    }
    for (const click of [[], [undefined], [0], [5, 6], [NaN], [Infinity]]) {
      assert.equal(crossesConfirmation(click, completion(8)), false);
    }
    assert.equal(crossesConfirmation(confirmed, undefined), false);
    assert.equal(crossesConfirmation(confirmed, { kind: 'failed', at: 8 }), false);
  });
}
