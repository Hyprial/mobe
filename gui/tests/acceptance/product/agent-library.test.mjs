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
vi.mock('../support/home.mjs', () => ({ delay: async () => run.tick?.() }));

async function inspect(available, first, later, { missing, unknownDaemon, loading, transition, combined, hidden, disabled } = {}) {
  const name = 'agent.library.list';
  const agent = { agentId: 'original', uri: 'agent:owner:device:original' };
  const catalog = { digest: 'original', methods: [available
    ? { name, state: 'available', callable: true }
    : { name, state: 'unsupported', reason: 'DECLARED_ONLY', callable: false }] };
  const page = new EventEmitter();
  const root = 'http://localhost/';
  const frame = {};
  let count = 0, clicked = false, left = false, stopped = false;
  const onLeave = [];
  let finishRead;
  let ticks = 0;
  run.tick = () => { if (++ticks === 2) finishRead?.(); };
  const emptyPage = { schemaVersion: 1, method: name, requestId: 'first-read', dispatch: 'dispatched', ok: true, result: { items: [], nextCursor: null } };
  const emit = target => {
    count += 1;
    const headers = () => ({ 'x-mobe-catalog-digest': 'original', ...target.headers });
    page.emit('request', {
      headers: () => ({ 'x-mobe-catalog-digest': 'original', ...target.requestHeaders }),
      method: () => 'POST', frame: () => frame, url: () => root + 'daemon/request/' + name,
      postDataJSON: () => target.params ?? { name: target === 'other' ? target : 'original' },
      response: async () => {
        if (target === 'pending' || target.pending) return new Promise(() => {});
        if (typeof target !== 'string') {
          return {
            status: () => target.status, headers,
            json: async () => {
              if (target.envelope) return { ...emptyPage, ...target.envelope };
              if (target.slow) {
                await new Promise(resolve => { finishRead = resolve; });
                return emptyPage;
              }
              if (target.pendingBody) return new Promise(() => {});
              if (target.onLeave) {
                await new Promise(resolve => onLeave.push(resolve));
                return target.onLeave === 'empty' ? emptyPage : { ok: false };
              }
              return JSON.parse('not JSON');
            },
          };
        }
        return { status: () => 200, headers, json: async () => emptyPage };
      },
    });
  };
  const locator = label => ({
    first() { return this; },
    filter() { return this; },
    locator,
    waitFor: async () => {
      if (loading && label === '暂无资料，请在运行设置中选择资料库。') {
        throw Object.assign(new Error('empty view still loading'), { name: 'TimeoutError' });
      }
    },
    isEnabled: async () => available,
    isVisible: async () => available && label === (loading ? '正在读取资料' : '运行设置'),
    getAttribute: async () => String((label === '资料库') === (available && !left)),
    click: async () => {
      if (label === '资料库') clicked = true;
      if (label === '设置') {
        assert.ok(clicked);
        left = true;
        for (const done of onLeave) done();
        later.forEach(emit);
      }
    },
    count: async () => {
      const shown = Number(clicked && !left && (available
        ? label === (loading ? '正在读取资料' : '暂无资料，请在运行设置中选择资料库。') : label === '.toast-host .toast-text:visible'));
      if (transition && label === '正在读取资料') loading = false;
      return shown;
    },
    evaluate: async () => ({ platform: ['alpha'], credentials: ['网关账号'], model: ['library-model-test'] }),
    allInnerTexts: async () => {
      if (label === '.ui-list-row__title:visible') return ['alpha'];
      return ['alpha · library-model-test'];
    },
  });
  Object.assign(page, {
    page: () => page, url: () => root, mainFrame: () => frame,
    panel: () => { first.forEach(emit); return page; },
    evaluate: async fn => {
      assert.ok(clicked && !left);
      const doc = document.implementation.createHTMLDocument();
      const info = doc.createElement('aside');
      doc.body.append(info);
      const add = (tag, value, attributes = {}, scope = info) => {
        const node = doc.createElement(tag);
        node.textContent = value;
        for (const [key, v] of Object.entries(attributes)) node.setAttribute(key, v);
        node.checkVisibility = () => !node.hidden;
        node.getBoundingClientRect = () => ({ width: 65, height: 20 });
        scope.append(node);
        return node;
      };
      add('button', '资料库', { role: 'tab', 'aria-selected': String(available) });
      add('button', '设置', { role: 'tab', 'aria-selected': String(!available) });
      if (available) {
        if (loading) add('div', '正在读取资料');
        if (!loading || combined) {
          const group = add('div', '');
          add('span', '暂无资料，请在运行设置中选择资料库。', {}, group).hidden = !!hidden;
          add('button', '运行设置').disabled = !!disabled;
        }
      } else {
        const host = add('div', '', { class: 'toast-host' }, doc.body);
        add('div', '资料库暂不可用。', { class: 'toast-text' }, host);
      }
      const frame = fn(info);
      if (transition) loading = false;
      return frame;
    },
    locator, getByText: locator, getByRole: locator, control: locator,
    evaluateHandle: async () => ({
      evaluate: fn => fn({ exposed: () => false, stop: () => { stopped = true; } }),
      dispose() {},
    }),
  });
  run.browser = {
    fixture: { agent }, ipc: async () => unknownDaemon ? null : catalog, page, initialSession: { catalog: missing ? null : catalog },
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
        if (!(error instanceof assert.AssertionError) && error.name !== 'TimeoutError') throw error;
        results[key] = 'FAIL';
        return false;
      }
    },
  });
  delete run.tick;
  assert.equal(page.listenerCount('request'), 0);
  assert.ok(left && stopped);
  assert.equal(results.action, 'PASS');
  assert.equal(results.outcome, 'PASS');
  return results.recovery;
}

for (const [label, changes, verdict] of [
  ['schema', { envelope: { schemaVersion: 2 } }, 'FAIL'],
  ['method', { envelope: { method: 'agent.list' } }, 'FAIL'],
  ['dispatch', { envelope: { dispatch: 'not-dispatched' } }, 'FAIL'],
  ['missing request id', { envelope: { requestId: null } }, 'FAIL'],
  ['header id', { envelope: { requestId: '' }, headers: { 'x-mobe-request-id': 'fallback' } }, 'PASS'],
  ['absent digest', { headers: { 'x-mobe-catalog-digest': undefined } }, 'FAIL'],
  ['digest mismatch', { headers: { 'x-mobe-catalog-digest': 'other' } }, 'FAIL'],
  ['bad digest while body pending', { headers: { 'x-mobe-catalog-digest': 'other' }, pendingBody: true }, 'FAIL'],
]) test('F18.02 checks the transport receipt even after leaving the page: ' + label, async () => {
  const reply = { status: 200, envelope: {}, ...changes };
  if (reply.pendingBody) delete reply.envelope;
  assert.equal(await inspect(true, ['original'], [reply]), verdict);
  assert.equal(await inspect(true, ['original'], [reply], { missing: true }), verdict === 'PASS' ? 'BLOCKED' : verdict);
  assert.equal(await inspect(true, [reply], []), verdict);
});

for (const [label, sent, received, pendingBody, verdict] of [
  ['rotated request with old receipt', 'updated', 'original', false, 'FAIL'],
  ['rotated request with matching receipt', 'updated', 'updated', false, 'PASS'],
  ['rotated request with old receipt and unfinished body', 'updated', 'original', true, 'FAIL'],
  ['rotated request with valid headers and unfinished body', 'updated', 'updated', true, 'BLOCKED'],
  ['rotated request without response digest', 'updated', undefined, false, 'FAIL'],
  ['session fallback with matching receipt', undefined, 'original', false, 'PASS'],
  ['session fallback with different receipt', undefined, 'updated', false, 'FAIL'],
]) test('F18.02 checks the digest of each original or late request: ' + label, async () => {
  const read = {
    status: 200,
    requestHeaders: { 'x-mobe-catalog-digest': sent },
    headers: { 'x-mobe-catalog-digest': received },
    ...(pendingBody ? { pendingBody } : { envelope: {} }),
  };
  assert.equal(await inspect(true, ['original'], [read]), verdict);
  assert.equal(await inspect(true, [read], []), verdict);
  assert.equal(await inspect(true, ['original'], [read], { unknownDaemon: true }), verdict === 'FAIL' ? 'FAIL' : 'BLOCKED');
  if (sent) assert.equal(await inspect(true, ['original'], [read], { missing: true }), verdict === 'FAIL' ? 'FAIL' : 'BLOCKED');
});

const delayed = { status: 200, onLeave: 'empty' };
const wrong = { pending: true, params: { name: 'other' } };
const pending = { status: 200, pendingBody: true };

for (const [label, before, after, state, expected] of [
  ['loading makes way for empty between samples', ['original'], [], { loading: true, transition: true }, 'PASS'],
  ['simultaneous empty and loading', ['original'], [], { loading: true, combined: true }, 'FAIL'],
  ['hidden original empty state', ['original'], [], { hidden: true }, 'FAIL'],
  ['disabled settings action', ['original'], [], { disabled: true }, 'FAIL'],
  ['a first read can finish on the active page after the placeholder', [{ status: 200, slow: true }], [], {}, 'PASS'],
  ['a completed prefetch is valid', ['original'], [], {}, 'PASS'],
  ['the first response cannot confirm a screen left earlier', [delayed], [], {}, 'BLOCKED'],
  ['a failure after leaving keeps priority', [{ ...delayed, onLeave: 'error' }], [], {}, 'FAIL'],
  ['a valid prefetch and a late valid refresh', ['original', delayed], [], {}, 'PASS'],
  ['still loading the original body', [pending], [], { loading: true }, 'BLOCKED'],
  ['full response but stuck loading', ['original'], [], { loading: true }, 'FAIL'],
  ['known HTTP failure while loading', [pending, { status: 503 }], [], { loading: true }, 'FAIL'],
  ['late broken reply overrides loading', [pending], [{ status: 200 }], { loading: true }, 'FAIL'],
  ['incorrect target in flight after a valid prefetch', ['original', wrong], [], {}, 'FAIL'],
  ['incorrect target after leaving', ['original'], [wrong], {}, 'FAIL'],
  ['later page still in flight', [{ pending: true, params: { name: 'original', cursor: 'next' } }], [], {}, 'FAIL'],
  ['invalid page size in flight', [{ ...pending, params: { name: 'original', limit: 101 } }], [], {}, 'FAIL'],
  ['inconclusive capability only', ['original'], [], { missing: true }, 'BLOCKED'],
  ['inconclusive capability and pending read', [pending], [], { missing: true }, 'BLOCKED'],
  ['inconclusive capability and explicit error', [{ status: 502 }], [], { missing: true }, 'FAIL'],
  ['inconclusive capability and failed parse', [{ status: 200 }], [], { missing: true }, 'FAIL'],
  ['inconclusive capability and late error', [pending], [{ status: 503 }], { missing: true }, 'FAIL'],
  ['inconclusive capability and wrong target', [wrong], [], { missing: true }, 'FAIL'],
]) test('F18.02 decides from the original library page: ' + label, async () => {
  assert.equal(await inspect(true, before, after, state), expected);
});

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
