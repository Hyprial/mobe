import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { test, vi } from 'vitest';
import { removedChat } from './reader-actions.mjs';

const messages = [{ id: 'first', text: 'original' }, { id: 'second', text: 'comment' }];
const author = [
  { messageId: 'first', message: 'original' },
  { messageId: 'second', message: 'comment', replyTo: { messageId: 'first' } },
];
const denial = { ok: false, schemaVersion: 1, requestId: 'denied-read', method: 'conversations.history', dispatch: 'dispatched',
  code: 'CONVERSATION_NOT_MEMBER', data: { conversationId: 'g', reason: 'removed' } };
const clean = { ok: true, result: { ok: true, conversationId: 'g', entries: [], pageCompleteness: 'complete' } };
const list = present => ({ ok: true, result: { ok: true, conversations: present ? [{ conversationId: 'g' }] : [], nextCursor: null } });
const original = { ...clean, result: { ...clean.result, entries: [{ conversationId: 'g', messageId: 'first' }] } };

async function observe({ entry = 'open', directory = { kinds: ['group'] }, before, after, inClick, onRead } = {}) {
  vi.useFakeTimers();
  const chat = new EventEmitter();
  const frame = {};
  let clicked = false;
  let signal;
  function post(name, params, body, { origin = chat.url(), lag = 0, child = false, status = body.ok ? 200 : 403 } = {}) {
    chat.emit('request', {
      method: () => 'POST', url: () => origin + '/request/conversations.' + name,
      postDataJSON: () => params, frame: () => child ? {} : frame,
      response: async () => {
        if (lag > 0) await new Promise(resolve => setTimeout(resolve, lag));
        return { status: () => status, ok: () => status >= 200 && status < 300, json: async () => {
          if (name === 'history') onRead?.(body);
          return body;
        } };
      },
    });
  }
  const history = (body, params = {}, options) => post('history', { conversationId: 'g', mode: 'tail', ...params }, body, options);
  const count = n => ({ count: async () => n });
  const button = {
    ...count(Number(entry !== 'removed')), isVisible: async () => entry !== 'removed',
    isEnabled: async () => entry === 'open', and: () => ({ isVisible: async () => clicked }),
    evaluate: async (_fn, value) => { signal = value; },
    click: async () => {
      inClick?.(history);
      clicked = true;
      chat.emit('console', { type: () => 'debug', text: () => signal });
      after?.(history);
    },
  };
  const recent = {
    ...count(1), getAttribute: async () => 'ready',
    locator: selector => count(Number(!selector.includes('error') && entry !== 'removed')),
  };
  Object.assign(chat, {
    mainFrame: () => frame, url: () => 'http://test.invalid',
    getByRole: () => ({ locator: () => ({ getByRole: () => button }) }),
    locator: selector => selector.includes('data-recents') ? recent : {
      waitFor: async () => {}, isVisible: async () => true, getAttribute: async () => 'ready',
    },
    evaluate: async () => ({ rows: [], highlights: [], quotes: [], text: '' }),
    bringToFront: async () => {},
    reload: async () => {
      history(original);
      chat.emit('framenavigated', frame);
      post('list', directory, list(entry !== 'removed'));
      before?.(history, post);
    },
  });
  try {
    const observed = removedChat({ chat, messages, post: { conversationId: 'g' } }, author)
      .catch(error => {
        if (error instanceof assert.AssertionError && error.actual === 'exposed') return 'exposed';
        throw error;
      });
    await vi.runAllTimersAsync();
    return await observed;
  } finally {
    vi.useRealTimers();
    assert.deepEqual(chat.eventNames(), []);
  }
}

for (const [terminal, body] of Object.entries({ denied: denial, read: clean })) {
  for (const { id } of messages) {
    for (const [kind, value] of Object.entries({ row: { messageId: id }, quote: { replyTo: { messageId: id } } })) {
      test('history exposed before clicking stays exposed after ' + [terminal, kind, id].join(' '), async () => {
        const entries = [{ conversationId: 'g', ...value }];
        assert.equal(await observe({
          before: emit => emit({ ok: true, result: { ok: true, conversationId: 'g', entries } }),
          after: emit => emit(body),
        }), 'exposed');
      });
    }
  }
  test('only the new main frame, origin and group count for ' + terminal, async () => {
    assert.equal(await observe({
      before: emit => {
        emit(original, { conversationId: 'other' });
        emit(original, {}, { origin: 'http://other.invalid' });
        emit(original, {}, { child: true });
      },
      after: emit => emit(body),
    }), terminal);
  });
}

for (const entry of ['removed', 'disabled', 'open']) {
  test('late pre-click responses take priority over ' + entry, async () => {
    assert.equal(await observe({
      entry, before: emit => emit(original, {}, { lag: 500 }), after: emit => emit(denial),
    }), 'exposed');
  });
}

for (const body of [denial, clean]) {
  test('pre-click history cannot confirm a new open, ok=' + body.ok, async () => {
    assert.equal(await observe({ before: emit => emit(body, {}, { lag: 500 }) }), null);
    assert.equal(await observe({ inClick: emit => emit(body) }), null);
  });
}

test('a handled denial does not hide the later original from the same open', async () => {
  const read = [];
  const state = await observe({
    after: emit => {
      emit(denial);
      emit(original, {}, { lag: 500 });
    },
    onRead: body => read.push(body),
  });
  assert.deepEqual(read, [denial, original]);
  assert.equal(state, 'exposed');
});

test('only a complete group listing can prove the original entry disappeared', async () => {
  assert.equal(await observe({ entry: 'removed', directory: {} }), null);
  assert.equal(await observe({ entry: 'removed', directory: { kinds: ['direct'] } }), null);
  assert.equal(await observe({ entry: 'removed' }), 'removed');
  assert.equal(await observe({ entry: 'disabled' }), 'disabled');
});

test('a late group directory supersedes an early direct-only response', async () => {
  assert.equal(await observe({
    entry: 'removed', directory: {},
    before: (_, post) => post('list', { kinds: ['group'] }, list(true), { lag: 500 }),
  }), null);
});

test('a stale absence cannot supersede a newer group listing or an interrupted refresh', async () => {
  const groups = { kinds: ['group'] };
  for (const status of [200, 500]) {
    assert.equal(await observe({ entry: 'removed', before: (_, post) => {
      post('list', groups, list(false), { lag: 500 });
      post('list', groups, list(true), { status });
    } }), null);
  }
  assert.equal(await observe({ entry: 'removed', before: (_, post) => {
    post('list', groups, list(true), { lag: 500 });
    post('list', groups, list(false));
    post('list', { kinds: ['direct'] }, list(true));
  } }), 'removed');
});

test('a history retry needs a complete initial page or an exact denial', async () => {
  assert.equal(await observe({ after: emit => emit(denial, {}, { status: 500 }) }), null);
  assert.equal(await observe({ after: emit => emit({ ok: false, error: denial }) }), null);
  const partial = { ok: true, result: { ok: true, entries: [], conversationId: 'g' } };
  const pending = { ...partial, result: { ...partial.result, pageCompleteness: 'syncing' } };
  assert.equal(await observe({ after: emit => emit(partial) }), null);
  assert.equal(await observe({ after: emit => emit(clean, { mode: 'older', cursor: 'previous' }) }), null);
  assert.equal(await observe({ after: emit => emit(clean, { mode: 'after', cursor: 'later' }) }), null);
  assert.equal(await observe({ after: emit => { emit(pending); emit(clean, {}, { lag: 250 }); } }), 'read');
  assert.equal(await observe({ after: emit => { emit(partial); emit(denial); } }), 'denied');
});

test('the last history request must succeed even when a prior denial arrives late', async () => {
  for (const lag of [0, 500]) {
    assert.equal(await observe({ after: emit => {
      emit(denial, {}, { lag });
      emit(clean, {}, { status: 500 });
    } }), null);
    assert.equal(await observe({ after: emit => {
      emit(denial, {}, { lag });
      emit(clean);
    } }), 'read');
  }
});
