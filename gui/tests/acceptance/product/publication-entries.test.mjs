import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { test, vi } from 'vitest';
import { confirmsEntry, confirmsPublication, viewPublication } from './publication-entries.mjs';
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
  const syncing = withTicket('syncing', 'recovery');
  const partial = withTicket('partial', 'recovery', { ticket: 'recovery' });
  assert.ok(!confirmsEntry(original, 'list', [syncing], local));
  assert.ok(!confirmsEntry(original, 'list', [syncing, partial], local));
  assert.ok(confirmsEntry(original, 'list', [syncing, partial], { ...local, local: false, partial: true }));
  assert.ok(confirmsEntry(original, 'list', [syncing, withTicket('complete', 'recovery', { ticket: 'recovery' })], { ...local, local: false }));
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
  const pending = withTicket('syncing', 'recovery');
  pending.body.result.items = [];
  const recovered = withTicket('complete', 'recovery', { ticket: 'recovery' });
  assert.ok(confirmsEntry(original, 'list', [pending, recovered], complete));
  assert.ok(!confirmsEntry(original, 'list', [page([], 'complete'), recovered], complete));
  assert.ok(!confirmsEntry(original, 'list', [page([]), page([post])], local));
});

test('the receipt item in a targeted read must be the original post', () => {
  const wrong = { ...detail, body: { ok: true, result: { item: { ...post, blockId: 'different' } } } };
  assert.ok(!confirmsEntry(original, 'chat', [page([post]), wrong], local));
});

const withTicket = (state, ticket, params = {}) => {
  const read = page([post], state);
  return { ...read, params, body: { ok: true, result: { ...read.body.result, ticket } } };
};

for (const scope of [{ tag: 'progress' }, { conversationId: 'group' }, { cursor: 'next' }, { org: 'other' }, ref]) {
  test('another recovery cannot change first-page notices ' + JSON.stringify(scope), () => {
    const elsewhere = { ...page([post], 'complete'), params: scope };
    assert.equal(confirmsEntry(original, 'list', [page([post]), elsewhere], complete), false);
    assert.equal(confirmsEntry(original, 'list', [page([post]), elsewhere], local), true);
    const partial = { ...local, local: false, partial: true };
    assert.equal(confirmsEntry(original, 'list', [page([post], 'partial'), elsewhere], partial), true);
    const unrelated = { ...page([], 'syncing'), params: scope };
    assert.equal(confirmsEntry(original, 'list', [page([post]), unrelated], local), true);
  });
}

test('the first recovery is settled only by a matching ticket in the same scope', () => {
  const scope = { org: 'org-a', limit: 20 };
  const pending = withTicket('syncing', 'first', scope);
  const poll = { ...scope, ticket: 'first' };
  const terminal = withTicket('complete', 'first', poll);
  for (const mismatch of [
    withTicket('complete', 'unrelated', { ...scope, ticket: 'unrelated' }),
    withTicket('complete', 'first', { ...poll, tag: 'progress' }),
    withTicket('complete', 'first', { ...poll, org: 'org-b' }),
    withTicket('complete', 'first', { ...poll, limit: 5 }),
    withTicket('complete', 'changed', poll),
    withTicket('complete', 'another', scope),
  ]) assert.equal(confirmsEntry(original, 'list', [pending, mismatch], complete), false);
  assert.equal(confirmsEntry(original, 'list', [terminal], complete), false);
  const elsewhere = withTicket('unpaired', 'first', { ...poll, conversationId: 'other' });
  assert.equal(confirmsEntry(original, 'list', [pending, elsewhere, terminal, elsewhere], complete), true);
});

async function ordinaryEntry(frames) {
  vi.useFakeTimers();
  const host = document.createElement('main');
  host.className = 'app-main';
  host.innerHTML = '<button>动态</button><section class="ui-shell-page"><h1>动态</h1><div data-page="feed"></div></section>';
  document.body.append(host);
  const feed = host.querySelector('[data-page]');
  feed.checkVisibility = () => !feed.hidden;
  const button = host.querySelector('button');
  const browser = new EventEmitter();
  const frame = {};
  let marker;
  const key = ref.conversationId + '/' + ref.blockId;
  const handle = value => ({ evaluate: async fn => fn(value), dispose() {} });
  const schedule = ({ at, cards = [ref], state, read, mutate, duration = 0, paint = true, filtered = false, pinned = false }) => {
    setTimeout(() => {
      const startTime = performance.timeOrigin + performance.now();
      if (read) browser.emit('request', {
        timing: () => ({ startTime, responseEnd: duration }),
        method: () => 'POST', url: () => browser.url() + read.method, frame: () => frame,
        postDataJSON: () => read.params,
        response: async () => ({
          status: () => read.status,
          json: async () => {
            if (duration > 0) await new Promise(resolve => setTimeout(resolve, duration));
            return read.body;
          },
        }),
      });
      if (mutate) return mutate(feed);
      if (!paint) return;
      const notice = state === 'syncing' ? '正在同步动态…' : state === 'unpaired' ? '当前仅显示本机动态。'
        : state === 'partial' ? '部分动态尚未同步' : '';
      const header = host.querySelector('h1');
      header.textContent = filtered ? '#progress' : '动态';
      const content = cards.map(({ conversationId, blockId }) =>
        '<article class="feed-card' + (pinned ? ' feed-card--target' : '') + '" data-block-key="' +
        conversationId + '/' + blockId + '" data-conversation-id="' + conversationId + '" data-block-id="' + blockId + '"></article>');
      feed.innerHTML = (notice ? '<p class="feed-notice__text">' + notice + '</p>' : '') +
        (cards.length ? '<div class="feed-list">' + content.join('') + '</div>' : '<div class="ui-state ui-state--neutral">暂无动态</div>');
      for (const node of host.querySelectorAll('*')) {
        Object.defineProperty(node, 'innerText', { configurable: true, get: () => node.textContent });
        node.checkVisibility = () => !node.hidden;
      }
    }, at);
  };
  const control = {
    evaluate: async (_, id) => { marker = id; },
    evaluateHandle: async (fn, arg) => handle(fn(button, arg)),
    click: async () => {
      browser.emit('console', { type: () => 'debug', text: () => marker });
      button.click();
      frames.forEach(schedule);
    },
  };
  const target = () => feed.querySelector('[data-block-key="' + key + '"]');
  const locator = (selector = '') => ({
    locator, first: () => locator(selector), filter: () => locator(selector),
    getByRole: (_, options) => options?.name instanceof RegExp ? control : locator(),
    getByText: text => ({ filter: () => ({ count: async () => Number(feed.textContent.includes(text)) }) }),
    click: async () => {}, isVisible: async () => true,
    waitFor: async () => {
      if (selector.includes('data-block-key')) {
        for (let i = 0; i < 200 && !target(); i++) await new Promise(resolve => setTimeout(resolve, 20));
        assert.ok(target());
      }
    },
    count: async () => selector === '.feed-card--target' ? feed.querySelectorAll(selector).length : 1,
    getAttribute: async name => name === 'aria-current' ? 'true' : target()?.getAttribute(name),
    innerText: async () => selector === '.feed-card__publisher' ? 'author' : 'title',
    evaluate: async () => original.message,
    allTextContents: async () => ['#progress'],
  });
  Object.assign(browser, locator(), {
    url: () => 'http://localhost/', mainFrame: () => frame,
    evaluateHandle: async (fn, arg) => handle(fn(arg)),
    getByText: text => locator().getByText(text),
  });
  try {
    const run = viewPublication({ page: browser, count: () => 1 }, { ...original, publisher: 'author', title: 'title' }, 'list')
      .then(() => true, error => error);
    await vi.advanceTimersByTimeAsync(25000);
    const result = await run;
    assert.equal(browser.listenerCount('request'), 0);
    assert.equal(browser.listenerCount('console'), 0);
    return result;
  } finally {
    host.remove();
    vi.useRealTimers();
  }
}

test('a scoped poll cannot finish an ordinary recovery or change its terminal notice', () => {
  const start = withTicket('syncing', 'a');
  const finish = withTicket('unpaired', 'a', { ticket: 'a' });
  const elsewhere = withTicket('complete', 'a', { ticket: 'a', tag: 'other' });
  const stillOpen = withTicket('syncing', 'b');
  const invalid = withTicket('syncing', '');
  for (const route of ['immediate', 'list', 'chat']) {
    assert.equal(confirmsEntry(original, route, [start, elsewhere], complete), false);
    assert.equal(confirmsEntry(original, route, [start, finish, elsewhere], complete), false);
    assert.equal(confirmsEntry(original, route, [start, finish, elsewhere], local), true);
    assert.equal(confirmsEntry(original, route, [start, finish, stillOpen], local), false);
    assert.equal(confirmsEntry(original, route, [invalid, finish], local), false);
    assert.equal(confirmsEntry(original, route, [start, finish], { ...local, syncing: true }), false);
  }
});

test('an unrelated refresh during the gap between polls cannot end the wait', async () => {
  const start = { at: 10, state: 'syncing', read: withTicket('syncing', 'first') };
  const unrelated = { at: 200, read: withTicket('complete', 'other', { tag: 'x' }) };
  const end = { at: 3100, state: 'unpaired', read: withTicket('unpaired', 'first', { ticket: 'first' }) };
  assert.equal(await ordinaryEntry([start, unrelated, end]), true);
  assert.ok(await ordinaryEntry([start, unrelated]) instanceof Error);
});

for (const [name, params] of Object.entries({
  filtered: { tag: 'x' }, paged: { cursor: 'next' }, organization: { org: 'other' }, size: { limit: 5 },
})) {
  const start = { at: 10, state: 'syncing', read: withTicket('syncing', 'first') };
  const other = { at: 200, read: withTicket('complete', 'other', params) };
  const end = { at: 3100, state: 'unpaired', read: withTicket('unpaired', 'first', { ticket: 'first' }) };
  const retry = { at: 3400, state: 'unpaired', read: page([post]) };
  test('an unrelated ' + name + ' render cannot hide a missing terminal card', async () => {
    assert.ok(await ordinaryEntry([start, other, { ...end, cards: [] }, retry]) instanceof assert.AssertionError);
  });
  test('an unrelated empty ' + name + ' render cannot disprove the terminal card', async () => {
    assert.equal(await ordinaryEntry([start, { ...other, cards: [] }, end]), true);
  });
}

test('a fresh response cannot supply an unobserved first render', async () => {
  const first = { at: 100, read: page([post], 'complete'), paint: false };
  const retry = { at: 400, read: page([post], 'complete') };
  assert.ok(await ordinaryEntry([first, retry]) instanceof assert.AssertionError);
});

test('only the first poll ticket can identify the original terminal render', async () => {
  const start = { at: 10, state: 'syncing', read: withTicket('syncing', 'first') };
  const overlap = { at: 500, read: withTicket('complete', 'other') };
  const end = { at: 2500, read: withTicket('complete', 'first', { ticket: 'first' }) };
  const retry = { at: 2700, read: page([post], 'complete') };
  assert.ok(await ordinaryEntry([start, overlap, { ...end, cards: [] }, retry]) instanceof assert.AssertionError);
  assert.equal(await ordinaryEntry([start, { ...overlap, cards: [] }, end]), true);
});

test('the response finish, not the poll start, bounds the first render', async () => {
  const start = { at: 10, state: 'syncing', read: withTicket('syncing', 'first') };
  const poll = { at: 200, read: withTicket('unpaired', 'first', { ticket: 'first' }), paint: false, duration: 600 };
  const other = { at: 410, read: withTicket('complete', 'other', { org: 'elsewhere' }) };
  const retry = { at: 1100, state: 'unpaired', read: page([post]) };
  const shown = { at: 815, state: 'unpaired' };
  assert.ok(await ordinaryEntry([start, poll, other, { ...shown, cards: [] }, retry]) instanceof assert.AssertionError);
  assert.equal(await ordinaryEntry([start, poll, { ...other, cards: [] }, shown]), true);
});

for (const [originalState, earlierState] of [
  ['unpaired', 'complete'], ['complete', 'unpaired'], ['partial', 'complete'],
  ['complete', 'partial'], ['unpaired', 'partial'], ['partial', 'unpaired'],
]) {
  const start = { at: 10, state: 'syncing', read: withTicket('syncing', 'first') };
  const poll = { at: 200, duration: 600, paint: false, read: withTicket(originalState, 'first', { ticket: 'first' }) };
  const display = { at: 815, state: originalState };
  const wrong = { ...display, state: earlierState };
  const label = originalState + ' after ' + earlierState;
  for (const at of [100, 300]) {
    test('the original poll determines the hint for ' + label + ' with another request at ' + at, async () => {
      const other = { at, duration: 410 - at, paint: false, read: withTicket(earlierState, 'other') };
      const steps = at < poll.at ? [start, other, poll] : [start, poll, other];
      assert.equal(await ordinaryEntry([...steps, display]), true);
      assert.ok(await ordinaryEntry([...steps, wrong]) instanceof assert.AssertionError);
    });
  }
  test('a painted refresh cannot fix a wrong first hint for ' + label, async () => {
    const refresh = { at: 960, state: earlierState, read: withTicket(earlierState, 'refresh') };
    assert.ok(await ordinaryEntry([start, poll, wrong, refresh]) instanceof assert.AssertionError);
    assert.equal(await ordinaryEntry([start, poll, display, refresh]), true);
    assert.ok(await ordinaryEntry([start, poll, display, { ...refresh, state: originalState }]) instanceof assert.AssertionError);
  });
  test('a later response without a paint cannot change a displayed hint for ' + label, async () => {
    const other = { at: 300, duration: 600, paint: false, read: withTicket(earlierState, 'other') };
    assert.equal(await ordinaryEntry([start, poll, other, display]), true);
    assert.ok(await ordinaryEntry([start, poll, other, wrong]) instanceof assert.AssertionError);
  });
}

const mutations = {
  title: feed => feed.querySelector('[data-block-key]').setAttribute('title', 'hover'),
  counter: feed => { feed.querySelector('[data-block-key]').append('评论 2'); },
  footer: feed => { feed.append(document.createElement('button')); },
  style: feed => feed.querySelector('[data-block-key]').classList.add('hover'),
};

for (const [name, mutate] of Object.entries(mutations)) {
  const start = { at: 10, state: 'syncing', read: withTicket('syncing', 'first') };
  const poll = { at: 200, duration: 600, paint: false, read: withTicket('unpaired', 'first', { ticket: 'first' }) };
  const old = { at: 410, state: 'unpaired', read: withTicket('unpaired', 'other') };
  const rendered = { at: 815, state: 'unpaired' };
  const retry = { at: 1100, state: 'unpaired', read: withTicket('unpaired', 'last') };
  test('an unrelated ' + name + ' change cannot stand in for the original list', async () => {
    const setup = [start, poll, old, { at: 805, mutate }];
    assert.ok(await ordinaryEntry([...setup, { ...rendered, cards: [] }, retry]) instanceof assert.AssertionError);
    assert.ok(await ordinaryEntry([...setup, { ...rendered, state: 'complete' }, retry]) instanceof assert.AssertionError);
    assert.ok(await ordinaryEntry([...setup, retry]) instanceof assert.AssertionError);
    assert.equal(await ordinaryEntry([...setup, rendered, retry]), true);
    assert.equal(await ordinaryEntry([start, poll, { ...old, state: 'complete' }, { at: 805, mutate }, rendered]), true);
  });
  test('an unrelated ' + name + ' change cannot apply an unpainted refresh', async () => {
    const extra = { at: 900, read: withTicket('complete', 'other'), paint: false };
    assert.equal(await ordinaryEntry([start, poll, rendered, extra, { at: 950, mutate }]), true);
  });
}

test('a change to the visible recovery status can complete an existing list', async () => {
  const start = { at: 10, state: 'syncing', read: withTicket('syncing', 'first') };
  const poll = { at: 200, paint: false, read: withTicket('complete', 'first', { ticket: 'first' }) };
  const clear = { at: 215, mutate: feed => feed.querySelector('.feed-notice__text').remove() };
  assert.equal(await ordinaryEntry([start, poll, clear]), true);
});

test('a visible list with unchanged nodes needs evidence of the original update', async () => {
  const start = { at: 10, state: 'syncing', read: withTicket('syncing', 'first') };
  const old = { at: 170, read: withTicket('complete', 'other') };
  const poll = { at: 200, paint: false, read: withTicket('complete', 'first', { ticket: 'first' }) };
  const touch = { at: 215, mutate: mutations.title };
  const repaint = { at: 225, mutate: feed => {
    const card = feed.querySelector('[data-block-key]');
    const next = card.cloneNode(true);
    next.checkVisibility = card.checkVisibility;
    card.replaceWith(next);
  } };
  assert.ok(await ordinaryEntry([start, old, poll, touch]) instanceof assert.AssertionError);
  assert.equal(await ordinaryEntry([start, old, poll, repaint]), true);
});

test('unknown completion cannot prove which first page was rendered', async () => {
  const other = { at: 20, read: withTicket('complete', 'other', { tag: 'x' }), duration: -1 };
  const shown = { at: 40, read: page([post], 'complete') };
  assert.ok(await ordinaryEntry([other, shown]) instanceof assert.AssertionError);
  assert.ok(await ordinaryEntry([{ ...shown, duration: -1 }]) instanceof assert.AssertionError);
});

const firstView = { at: 20, read: page([post], 'complete') };
const refresh = { ...firstView, at: 380 };
for (const [name, missed] of Object.entries({
  empty: { cards: [] },
  different: { cards: [{ ...ref, blockId: 'other' }] },
  pinned: { pinned: true },
  filtered: { filtered: true },
  duplicate: { cards: [ref, ref] },
})) {
  test('a later refresh cannot repair the first ordinary render: ' + name, async () => {
    assert.ok(await ordinaryEntry([{ ...firstView, ...missed }, refresh]) instanceof assert.AssertionError);
  });
}

test('an ordinary first render may include other posts', async () => {
  assert.equal(await ordinaryEntry([{ ...firstView, cards: [{ ...ref, conversationId: 'other' }, ref] }]), true);
});

test('a local card during a poll gap must wait for the corresponding terminal recovery', async () => {
  const start = { at: 10, state: 'syncing', read: withTicket('syncing', 'first') };
  const pending = { at: 1450, state: 'syncing', read: withTicket('syncing', 'first', { ticket: 'first' }) };
  const end = { at: 3100, read: withTicket('complete', 'first', { ticket: 'first' }) };
  assert.equal(await ordinaryEntry([start, pending, end]), true);
  assert.ok(await ordinaryEntry([start, { ...end, cards: [] }, { ...refresh, at: 3400 }]) instanceof assert.AssertionError);
});

test('the terminal reply must clear the syncing hint', async () => {
  const start = { at: 10, state: 'syncing', read: withTicket('syncing', 'first') };
  const end = { at: 420, state: 'syncing', read: withTicket('complete', 'first', { ticket: 'first' }) };
  assert.ok(await ordinaryEntry([start, end]) instanceof Error);
  assert.ok(await ordinaryEntry([start]) instanceof Error);
});
