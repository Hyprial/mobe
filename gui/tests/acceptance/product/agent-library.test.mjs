import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { test, vi } from 'vitest';
import './agent-library.mjs';

const run = vi.hoisted(() => ({}));
vi.mock('./journey.mjs', () => ({
  product: (code, exercise) => { run.exercise = exercise; },
  button: (region, label) => region.control(label),
}));
vi.mock('./agent-setup.mjs', () => ({
  agents: (visit, options) => run.seedIpc ? options.seed(run.seedIpc) : visit(run.browser),
  panel: page => page.panel(),
  tab: (region, label) => region.control(label),
  edit: page => page,
}));
vi.mock('./channel-fixture.mjs', () => ({ binding: { seed: async () => ({ agent: { uri: 'original' } }) }, channel: 'alpha', sentinel: 'synthetic-value' }));
vi.mock('../support/home.mjs', () => ({ delay: () => Promise.resolve() }));

async function inspect(available, first, later) {
  const name = 'agent.library.list';
  const agent = { agentId: 'original', uri: 'agent:owner:device:original' };
  const catalog = { methods: [available
    ? { name, state: 'available', callable: true }
    : { name, state: 'unsupported', reason: 'DECLARED_ONLY', callable: false }] };
  const page = new EventEmitter();
  const root = 'http://localhost/';
  const frame = {};
  let count = 0, clicked = false, left = false, stopped = false;
  const emit = target => {
    count += 1;
    page.emit('request', {
      method: () => 'POST', frame: () => frame, url: () => root + 'daemon/request/' + name,
      postDataJSON: () => ({ name: typeof target === 'string' ? target : 'original' }),
      response: async () => {
        if (target === 'pending') return new Promise(() => {});
        if (typeof target !== 'string') {
          return {
            status: () => target.status,
            json: async () => target.pendingBody ? new Promise(() => {}) : JSON.parse('not JSON'),
          };
        }
        return { status: () => 200, json: async () => ({ ok: true, result: { items: [], nextCursor: null } }) };
      },
    });
  };
  const locator = label => ({
    first() { return this; },
    filter() { return this; },
    locator,
    waitFor: async () => {},
    isEnabled: async () => available,
    isVisible: async () => available && label === '运行设置',
    getAttribute: async () => String((label === '资料库') === (available && !left)),
    click: async () => {
      if (label === '资料库') clicked = true;
      if (label === '设置') {
        assert.ok(clicked);
        left = true;
        later.forEach(emit);
      }
    },
    count: async () => Number(clicked && !left && (available
      ? label === '暂无资料，请在运行设置中选择资料库。' : label === '.toast-host .toast-text:visible')),
    evaluate: async () => ({ platform: ['alpha'], credentials: ['网关账号'], model: ['library-model-test'] }),
    allInnerTexts: async () => {
      if (label === '.ui-list-row__title:visible') return ['alpha'];
      return ['alpha · library-model-test'];
    },
  });
  Object.assign(page, {
    page: () => page, url: () => root, mainFrame: () => frame,
    panel: () => { first.forEach(emit); return page; },
    locator, getByText: locator, getByRole: locator, control: locator,
    evaluateHandle: async () => ({
      evaluate: fn => fn({ exposed: () => false, stop: () => { stopped = true; } }),
      dispose() {},
    }),
  });
  run.browser = {
    fixture: { agent }, ipc: async () => catalog, page, initialSession: { catalog },
    count: key => key === name ? count : 0,
  };
  const results = {};
  await run.exercise({
    block: key => { if (results[key] !== 'FAIL') results[key] = 'BLOCKED'; },
    check: async (key, fn) => {
      try {
        await fn();
        results[key] ??= 'PASS';
        return true;
      } catch (error) {
        if (!(error instanceof assert.AssertionError)) throw error;
        results[key] = 'FAIL';
        return false;
      }
    },
  });
  assert.equal(page.listenerCount('request'), 0);
  assert.ok(left && stopped);
  assert.equal(results.action, 'PASS');
  assert.equal(results.outcome, 'PASS');
  return results.recovery;
}

for (const [label, available, before, after, verdict] of [
  ['unavailable without a read', false, [], [], 'PASS'],
  ['unavailable with a late read', false, [], ['original'], 'FAIL'],
  ['unavailable with a late pending read', false, [], ['pending'], 'FAIL'],
  ['legal prefetch and refresh', true, ['original'], ['original'], 'PASS'],
  ['late wrong object', true, ['original'], ['other'], 'FAIL'],
  ['a late read cannot replace the missing first read', true, [], ['original'], 'BLOCKED'],
  ['plain text HTTP error', true, ['original'], [{ status: 502 }], 'FAIL'],
  ['HTTP error before a pending read', true, ['original'], [{ status: 503 }, 'pending'], 'FAIL'],
  ['pending read before an HTTP error', true, ['original'], ['pending', { status: 502 }], 'FAIL'],
  ['HTTP error with an unfinished body', true, ['original'], [{ status: 503, pendingBody: true }], 'FAIL'],
  ['bad JSON on a successful status', true, ['original'], [{ status: 200 }], 'FAIL'],
  ['successful headers without a body yet', true, ['original'], [{ status: 200, pendingBody: true }], 'BLOCKED'],
  ['unfinished refresh', true, ['original'], ['pending'], 'BLOCKED'],
  ['late wrong object alongside a pending read', true, ['original'], ['pending', 'other'], 'FAIL'],
  ['wrong prefetch before a valid refresh', true, ['other'], ['original'], 'FAIL'],
]) test('F18.02 keeps the clicked view and checks through listener removal: ' + label, async () => {
  assert.equal(await inspect(available, before, after), verdict);
});

for (const kind of [undefined, 'pi']) {
  test('F18.02 changes only the sample model and preserves the existing harness choice ' + (kind ?? 'unset'), async () => {
    const original = kind ? { kind, model: 'before' } : {};
    const members = [{ ref: 'original', role: 'harness' }, { ref: 'alpha', role: 'adapter' }];
    let cell = {
      revision: 2,
      members,
      params: { 'cell.members': { original, alpha: { adapter: 'alpha' } } },
    };
    const calls = [];
    run.seedIpc = async (method, params) => {
      calls.push(method);
      assert.equal(params.name, 'original');
      if (method === 'agent.cell.get') return { cell };
      assert.equal(method, 'agent.cell.update');
      assert.equal(params.expectedRevision, 2);
      assert.deepEqual(params.members, members);
      assert.deepEqual(params.params['cell.members'], {
        original: { ...original, model: 'library-model-test' },
        alpha: { adapter: 'alpha' },
      });
      cell = { ...cell, revision: 3, params: params.params };
    };
    try {
      await run.exercise({});
      assert.deepEqual(calls, ['agent.cell.get', 'agent.cell.update', 'agent.cell.get']);
    } finally {
      delete run.seedIpc;
    }
  });
}
