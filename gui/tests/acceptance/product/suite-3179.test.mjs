// @vitest-environment node
import { EventEmitter } from 'node:events';
import { describe, expect, it } from 'vitest';
import { checkJourneys } from './support/registration.mjs';
import {
  running, stopped, verifyStart, verifyHistory, checkResetHistory, verifyBinding, verifyCreated, reconciled, reviewPlan, recoverReset,
} from './support/agents.mjs';

const cases = {
  'F15.06': ['main-toggle', 'stopped', 'independent', 'draft', 'resume'],
  'F15.05': [
    'reset-main',
    'cancel',
    'access',
    'context',
    'setup',
    'configuration',
    'history'
  ],
  'F17.01': [
    'create',
    'draft',
    'add-account',
    'defaults',
    'feedback',
    'two-running',
    'same-harness',
    'assistant',
    'invalid-directory',
    'correct-directory',
    'start-failure',
    'next-step',
    'diagnostics',
    'repair-directory',
    'retry-start',
    'organisation',
    'open-chat',
    'independent-stop',
    'independent-start'
  ],
  'F17.06': [
    'lifecycle',
    'independent',
    'restart',
    'history',
    'pending',
    'unknown'
  ],
  'F17.07': [
    'reset-worker',
    'cancel',
    'context',
    'configuration',
    'directory',
    'unknown',
    'history',
    'preview',
    'identity',
    'tools',
    'grants',
    'files',
    'other-account',
    'group',
    'org',
    'platform'
  ]
};

function proposal({ early, cancel, changed, unwanted } = {}) {
  const original = [{ agentId: 'main', actor: 'Assistant' }];
  const agent = { agentId: 'new', actor: 'Notes', cwd: '/data' };
  const calls = [];
  const events = [];
  const create = () => calls.push({
    method: 'agent.create', params: { name: 'Notes' }, answer: { ok: true, result: { created: true, agent } },
  });
  let clicked;
  let attempts = 0;
  let acted = false;
  const page = { exposeFunction: async (_, callback) => { clicked = callback; } };
  const control = async key => {
    if (key === 'duty') return '核对资料';
    return acted && (!cancel || changed) ? [...original, agent] : original;
  };
  const answer = { getByRole: () => ({ isVisible: async () => false }) };
  const dialog = {
    innerText: async () => 'Notes 核对资料 /data',
    waitFor: async ({ state }) => events.push(state),
    getByRole: (_, { name }) => ({
      isVisible: async () => ++attempts > 1,
      isEnabled: async () => attempts > 2,
      evaluate: async () => events.push('armed'),
      click: async () => {
        if (early) create();
        events.push(name);
        acted = true;
        if (!cancel) clicked();
        if ((!cancel && !early) || unwanted) create();
      },
    }),
  };
  return reviewPlan({ calls, page }, { dialog, answer }, { control, original, since: 0, folder: '/data' }, cancel)
    .then(() => ({ calls, events, attempts }));
}

function resetAfterFailure({ enabled, retry, wrongOperation } = {}) {
  const page = new EventEmitter();
  const calls = [];
  const events = [];
  const old = { actor: 'Code', agentId: 'original', uri: 'agent:code' };
  const request = {};
  let handler;
  const list = () => calls.push({ method: 'agent.list', answer: { ok: true, result: { agents: [old] } } });
  page.route = async (_, callback) => { handler = callback; };
  page.getByText = () => ({ count: async () => 0 });
  const write = { method: 'agent.reset', params: { operationId: wrongOperation ? 'old' : 'op' } };
  const confirm = {
    dblclick: async () => {
      calls.push(write);
      void handler({
        request: () => request,
        fetch: async () => ({ json: async () => ({ ok: true, result: { actor: old.uri, reset: true } }) }),
        abort: async () => {
          list();
          events.push('failed');
          page.emit('requestfailed', request);
        },
      });
    },
    isEnabled: async () => Boolean(enabled && events.includes('failed')),
  };
  const alert = {
    waitFor: async () => events.push('alert'),
    innerText: async () => '请求已发出但结果未知；不会自动重试，请核对列表确认实际状态。',
  };
  const dialog = {
    getByRole: (role, options) => {
      if (role === 'alert') return alert;
      return options.name === '重置' ? confirm : { click: async () => events.push('close') };
    },
    waitFor: async ({ state }) => events.push(state),
  };
  const open = async (_, name) => {
    events.push(name);
    if (retry) calls.push(write);
    list();
  };
  return recoverReset({ calls, page }, dialog, old, 'op', open).then(() => events);
}

describe('agent journeys', () => {
  checkJourneys(cases);

  it('waits for the delayed usable dialog even when the text arrived first', async () => {
    const { calls, events, attempts } = await proposal();
    expect(attempts).toBeGreaterThan(2);
    expect(events).toEqual(['armed', '确认创建', 'hidden']);
    expect(calls).toHaveLength(1);
  });

  it('rejects creation during the wait for the actual click even if the receipt succeeds', async () => {
    await expect(proposal({ early: true })).rejects.toThrow(/before confirmation/);
  });

  it('requires both zero writes and the same objects after cancelling a plan', async () => {
    const { calls, events } = await proposal({ cancel: true });
    expect(calls).toEqual([]);
    expect(events).toEqual(['取消', 'hidden']);
    await expect(proposal({ cancel: true, changed: true })).rejects.toThrow();
    await expect(proposal({ cancel: true, unwanted: true })).rejects.toThrow();
  });

  it('can close the locked unknown-result dialog before the first fresh readback', async () => {
    await expect(resetAfterFailure()).resolves.toEqual(['failed', 'alert', 'close', 'hidden', 'Code']);
  });

  it('rejects an unlocked reset, another write or a mismatched operation after a lost receipt', async () => {
    for (const bad of [{ enabled: true }, { retry: true }, { wrongOperation: true }]) {
      await expect(resetAfterFailure(bad)).rejects.toThrow();
    }
  });

  it('rejects a lost member binding even with unchanged configuration fields', () => {
    const status = {
      agentId: 'code', member: 'worker', cell: { intentMatches: true },
      binding: { bindingRef: 'ref', bindingRevision: 1, configuration: { harness: 'pi', model: 'local/model' } },
    };
    verifyBinding(status, structuredClone(status), 'code');
    for (const change of [{ binding: null }, { member: 'other' }, { agentId: 'other' },
      { binding: { ...status.binding, configuration: { harness: 'pi', model: 'wrong' } } },
      { cell: { intentMatches: false } }]) {
      expect(() => verifyBinding(status, { ...status, ...change }, 'code')).toThrow();
    }
    expect(() => verifyBinding({ ...status, binding: null }, { ...status, binding: null }, 'code')).toThrow();
  });

  it('requires exactly one confirmed Notes creation with the reviewed duty and path', () => {
    const old = [{ agentId: 'main', actor: 'Assistant' }];
    const agent = { agentId: 'new', actor: 'Notes', cwd: '/data' };
    const call = { method: 'agent.create', params: { name: 'Notes' }, answer: { ok: true, result: { created: true, agent } } };
    const check = (before, writes, current, duty = '核对资料') =>
      verifyCreated(old, before, writes, current, duty, '/data');
    check(old, [call], [...old, agent]);
    expect(() => check([...old, agent], [call], [...old, agent])).toThrow();
    expect(() => check(old, [call, call], [...old, agent])).toThrow();
    expect(() => check(old, [call], [...old, { ...agent, cwd: '/elsewhere' }])).toThrow();
    expect(() => check(old, [call], [...old, agent], '其他')).toThrow();
    expect(() => check(old, [call], [...old, agent, { agentId: 'extra' }])).toThrow();
  });

  it('rejects an early refresh even if it finishes after the write failed', () => {
    const list = { method: 'agent.list', answer: { ok: true, result: { agents: [{ agentId: 'original' }] } } };
    const original = row => row.agentId === 'original';
    expect(reconciled([list], 1, original)).toBe(false);
    expect(reconciled([list, list], 1, original)).toBe(true);
    expect(reconciled([list, list], 1, row => row.agentId === 'different')).toBe(false);
    expect(reconciled([list], undefined, original)).toBe(false);
  });

  it('requires an actual start of the created Agent in the repaired directory', () => {
    const result = { accepted: true, running: true };
    const params = { name: 'stable-id', cwd: '/repaired', harness: 'pi' };
    const check = (input, response) => verifyStart({ ...params, ...input }, { ...result, ...response },
      'stable-id', '/repaired');
    check();
    expect(() => check({ name: 'same-display-name' })).toThrow();
    expect(() => check({ cwd: '/old' })).toThrow();
    expect(() => check({ harness: 'other' })).toThrow();
    expect(() => check({}, { accepted: false })).toThrow();
    expect(() => check({}, { running: false })).toThrow();
  });

  const old = { id: 'answer', sent: 'question', documentId: 'doc', chat: 'chat' };
  const second = { ...old, id: 'answer2', sent: 'question2' };
  const page = (overrides = {}, params = {}) => ({
    method: 'conversations.history', params: { conversationId: 'doc', mode: 'tail', ...params },
    answer: { ok: true, result: { ok: true, conversationId: 'doc', legacyConversationId: 'chat',
      mode: 'tail', nextCursor: null, nextOlderCursor: null, entries: [],
      pageCompleteness: 'complete', recordAvailable: true, ...overrides } },
  });

  it.each([
    page({ pageCompleteness: 'syncing' }), page({ pageCompleteness: 'unknown' }),
    page({ pageCompleteness: undefined }), page({ recordAvailable: false }), page({ recordAvailable: undefined }),
    page({ nextCursor: 'more' }), page({ nextOlderCursor: 'more' }), page({ nextCursor: undefined }),
    page({ conversationId: 'other' }), page({ legacyConversationId: 'other' }),
    page({}, { conversationId: 'other' }), page({}, { cursor: 'end' }),
    page({ mode: 'after' }, { mode: 'after', cursor: 'end' }), page({ mode: 'older' }),
    page({}, { mode: 'after' }),
  ].map(call => [call]))('rejects insufficient reset readback %#', call => {
    expect(() => verifyHistory(old, [call], [])).toThrow();
  });

  it('waits for a complete read before checking the UI and catches a late reply', async () => {
    const calls = [page(), page({ pageCompleteness: 'syncing' })];
    let reads = 0;
    const ui = { locator: () => ui, evaluateAll: async () => { reads++; return []; } };
    const result = checkResetHistory({ page: ui, calls }, 1, old);
    await new Promise(resolve => setImmediate(resolve));
    expect(reads).toBe(0);
    calls.push(page({ entries: [{ messageId: old.id }] }));
    await expect(result).rejects.toThrow();
    expect(reads).toBe(1);
  });

  it('checks the later page after a syncing empty page', () => {
    const syncing = page({ pageCompleteness: 'syncing' });
    verifyHistory(old, [syncing, page()], []);
    const delta = page({ mode: 'after' }, { mode: 'after', cursor: 'end' });
    expect(() => verifyHistory(old, [syncing, delta], [])).toThrow();
    verifyHistory(old, [page(), delta], []);
    verifyHistory(old, [page({ mode: undefined, nextOlderCursor: undefined }, { mode: undefined })], []);
    expect(() => verifyHistory(old, [page(), page({ pageCompleteness: 'unknown' })], [])).toThrow();
    expect(() => verifyHistory(old, [syncing, page({ entries: [{ messageId: old.id }] })], [])).toThrow();
  });

  it('rejects old questions, replies and copied content in readback or visible history', () => {
    verifyHistory(old, [page()], [], second);
    for (const messageId of [old.id, old.sent, second.sent, second.id]) {
      expect(() => verifyHistory(old, [page({ entries: [{ messageId }] })], [], second)).toThrow();
      expect(() => verifyHistory(old, [page()], [messageId], second)).toThrow();
    }
    expect(() => verifyHistory(old, [page({ entries: [{ messageId: 'copy', message: '红茶' }] })], [])).toThrow();
    expect(() => verifyHistory(old, [page()], [], { ...second, documentId: 'other' })).toThrow();
  });

  it('never treats a missing or stale run state as a running Agent', () => {
    expect(running({})).toBe(false);
    expect(stopped({})).toBe(false);
    expect(running({ runState: { baseState: 'idle', observationHealth: 'stale' } })).toBe(false);
    expect(running({ runState: { baseState: 'idle', observationHealth: 'current' } })).toBe(true);
  });
});
