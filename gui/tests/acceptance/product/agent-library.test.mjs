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

async function inspect(available, first, later, {
  missing, unknownDaemon, loading, transition, combined, hidden, disabled, link, navigation, message,
  emptyTitle = '暂无资料，请在运行设置中选择资料库。', split, outside, displaced, duringView, recheck, duringMarker, atClick, transient, firstTabs,
} = {}) {
  const name = 'agent.library.list';
  const agent = { agentId: 'original', uri: 'agent:owner:device:original' };
  const catalog = { digest: 'original', methods: [available
    ? { name, state: 'available', callable: true }
    : { name, state: 'unsupported', reason: 'DECLARED_ONLY', callable: false }] };
  const page = new EventEmitter();
  const session = Object.assign(new EventEmitter(), {
    send: async method => method === 'Page.getFrameTree' ? { frameTree: { frame: { id: 'top' } } } : {},
    detach: async () => {
      session.removeAllListeners();
      link?.onDetach?.();
    },
  });
  let mark;
  const root = 'http://localhost/';
  const frame = {};
  let count = 0, clicked = false, left = false, stopped = false;
  const onLeave = [];
  let finishRead, finishCell, finishDuringFinal, afterStop;
  let ticks = 0;
  run.tick = () => {
    if (++ticks >= 2) finishRead?.();
    finishCell?.();
    if (stopped) afterStop?.();
  };
  const emit = target => {
    count += 1;
    const requestId = 'library-' + count;
    const receipt = target.receipt ?? 'receipt-' + count;
    const emptyPage = { schemaVersion: 1, method: name, requestId: receipt, dispatch: 'dispatched', ok: true,
      result: { items: [], nextCursor: null } };
    const started = target.sent ?? (left ? 310 : 52 + count);
    const params = target.params ?? { name: target === 'other' ? target : 'original' };
    const request = { method: 'POST', url: root + 'daemon/request/' + name, postData: JSON.stringify(params) };
    if (!target.noTiming) {
      session.emit('Network.requestWillBeSent', { requestId, frameId: 'top', request, timestamp: started });
      const value = target.timedId ?? target.headers?.['x-mobe-request-id'] ?? receipt;
      if (!target.noResponse) session.emit('Network.responseReceived', {
        requestId, response: { headers: { 'X-Mobe-Request-Id': value } },
      });
      if (target.finish !== null) session.emit('Network.loadingFinished', {
        requestId, timestamp: target.finish ?? (target.onLeave ? 350 : started + 1),
      });
    }
    const headers = () => ({ 'x-mobe-catalog-digest': 'original', ...target.headers });
    page.emit('request', {
      headers: () => ({ 'x-mobe-catalog-digest': 'original', ...target.requestHeaders }),
      method: () => 'POST', frame: () => frame, url: () => root + 'daemon/request/' + name,
      postDataJSON: () => params,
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
  const saved = {
    cellId: 'bound-cell', revision: 3,
    members: [{ role: 'harness', ref: agent.uri }, { role: 'adapter', ref: 'alpha' }],
    params: { 'cell.members': { [agent.uri]: { model: 'library-model-test' }, alpha: { adapter: 'alpha' } } },
  };
  const cell = scope => {
    const copy = structuredClone(saved);
    link?.change?.(scope, copy);
    return copy;
  };
  const describe = scope => {
    if (link?.missing === scope) return;
    const target = link?.other === scope ? 'other' : scope === 'panel' ? agent.agentId : agent.uri;
    const digest = { 'x-mobe-catalog-digest': 'original' };
    const get = 'agent.cell.get';
    const started = scope === 'edit' ? link?.started ?? 301 : 200;
    const event = {
      request: { url: root + 'daemon/request/' + get, method: 'POST', postData: JSON.stringify({ name: target }) },
      frameId: 'top', timestamp: started,
    };
    if (link?.noEvent !== scope) session.emit('Network.requestWillBeSent', event);
    if (link?.extra === scope) session.emit('Network.requestWillBeSent', event);
    if (link?.subframe === scope) session.emit('Network.requestWillBeSent', { ...event, frameId: 'other', timestamp: 304 });
    page.emit('request', {
      headers: () => digest, method: () => 'POST', frame: () => frame, url: () => root + 'daemon/request/' + get,
      postDataJSON: () => ({ name: target }),
      timing: () => ({ startTime: scope === 'edit' ? link?.wallTime ?? started : link?.hoverWallTime ?? started }),
      response: async () => ({
        status: () => 200, headers: () => digest,
        json: async () => {
          if (link?.pending === scope) return new Promise(() => {});
          if (link?.lateCell === scope) await new Promise(done => { afterStop = done; });
          if (link?.slow === scope) await new Promise(done => { finishCell = done; });
          if (link?.afterPanel === scope) await new Promise(done => onLeave.push(done));
          if (link?.duringFinal === scope) await new Promise(done => { finishDuringFinal = done; });
          const receipt = { schemaVersion: 1, method: get, requestId: scope, dispatch: 'dispatched', ok: true,
            result: { ok: true, cell: cell(scope) } };
          if (link?.wrongMethod === scope) receipt.method = 'agent.list';
          return receipt;
        },
      }),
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
    evaluateHandle: async (_fn, title) => {
      mark = title;
      if (duringMarker && label === '运行设置') emit(duringMarker);
      return {
        evaluate: fn => fn({ stop: () => link?.noClick ? null : 300 }),
        dispose: async () => {},
      };
    },
    isEnabled: async () => available,
    isVisible: async () => available && label === (loading ? '正在读取资料' : '运行设置'),
    getAttribute: async () => label === '运行'
      ? String(left && !navigation?.wrongTab) : String((label === '资料库') === (available && !left)),
    click: async () => {
      navigation?.clicks.push(label);
      if (link?.interrupt?.label === label) {
        await new Promise(resolve => setImmediate(resolve));
        throw link.interrupt.error;
      }
      if (label === '编辑资料' || label === '运行设置') {
        if (link?.before) describe(link.before);
        if (atClick && label === '运行设置') {
          emit(atClick);
          await new Promise(done => setImmediate(done));
        }
        if (!link?.noClick) session.emit('Performance.metrics', {
          title: link?.otherMark ? 'unrelated' : mark, metrics: [{ name: 'Timestamp', value: 300 }],
        });
        describe('edit');
        if (link?.lag) describe('hover');
      }
      if (label === '资料库') clicked = true;
      if (label === '设置' || label === '运行设置') {
        assert.ok(clicked);
        left = true;
        for (const done of onLeave) done();
        later.forEach(emit);
      }
    },
    count: async () => {
      const shown = Number(clicked && !left && (available
        ? label === (loading ? '正在读取资料' : emptyTitle) : label === '.toast-host .toast-text:visible'));
      if (transition && label === '正在读取资料') loading = false;
      return shown;
    },
    evaluate: async () => ({ platform: ['alpha'], credentials: ['网关账号'], model: link ? [] : ['library-model-test'] }),
    allInnerTexts: async () => {
      if (label === '.ui-list-row__title:visible') return [link?.title ?? 'alpha'];
      if (label === '.ui-list-row__subtitle:visible' && link?.mismatch) return ['alpha · different'];
      return ['alpha · library-model-test'];
    },
  });
  Object.assign(page, {
    context: () => ({ newCDPSession: async () => session }),
    page: () => page, url: () => root, mainFrame: () => frame,
    panel: () => { describe('panel'); first.forEach(emit); return page; },
    evaluate: async (fn, input) => {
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
      const selection = input === 'settings' ? recheck?.tabs : firstTabs;
      firstTabs = undefined;
      add('button', '资料库', { role: 'tab', 'aria-selected': String(available && selection !== 'none') });
      add('button', '设置', { role: 'tab', 'aria-selected': String(!available || selection === 'both') });
      if (message) add('div', message);
      if (transient) {
        add('div', transient);
        transient = null;
      }
      if (input === 'settings' && recheck?.message) {
        const scope = recheck.toast ? add('div', '', { class: 'toast-host' }, doc.body) : info;
        add('div', recheck.message, recheck.toast ? { class: 'toast-text' } : {}, scope);
      }
      if (available) {
        if (loading) add('div', '正在读取资料');
        if (!loading || combined) {
          const group = add('div', '', { role: 'status', class: 'ui-state' });
          const titleOnly = input === 'settings' && recheck?.titleOnly;
          add('p', split || titleOnly ? '暂无资料' : emptyTitle, { class: 'ui-state__title' }, group).hidden = !!hidden;
          if (split && !titleOnly) {
            add('p', split.text ?? '请在运行设置中选择资料库。', { class: 'ui-state__description' },
              split.separate ? info : group).hidden = !!split.hidden;
            if (split.duplicate) add('p', '请在运行设置中选择资料库。', {}, group);
          }
          const elsewhere = outside || (displaced && input === 'settings');
          const container = elsewhere === 'nested' ? add('section', '', { role: 'status' }, group)
            : elsewhere === 'another' ? add('div', '', { class: 'ui-state' }) : elsewhere || split?.outside ? info : group;
          if (input !== 'settings' || !recheck?.gone) add('button', '运行设置', {}, container).disabled = !!disabled;
        }
      } else {
        const host = add('div', '', { class: 'toast-host' }, doc.body);
        add('div', '资料库暂不可用。', { class: 'toast-text' }, host);
      }
      const frame = fn(info, input);
      if (duringView) {
        emit(duringView);
        duringView = null;
      }
      if (transition) {
        loading = false;
        disabled = false;
      }
      return frame;
    },
    locator, getByText: locator, getByRole: locator, control: locator,
    evaluateHandle: async (fn, input) => {
      if (input === 'settings') {
        const sample = await page.evaluate(fn, input);
        return {
          evaluate: read => read(sample),
          getProperty: async key => {
            const target = sample[key];
            const result = target?.tagName === 'BUTTON' ? locator(target.textContent) : null;
            return { asElement: () => result, dispose: async () => {} };
          },
          dispose: async () => {},
        };
      }
      return {
        evaluate: fn => fn({ exposed: () => false, stop: () => { stopped = true; } }),
        dispose: async () => link?.onDispose?.(),
      };
    },
  });
  run.browser = {
    fixture: { agent, reference: { cellId: saved.cellId, revision: saved.revision } },
    ipc: async (method, params) => {
      if (method === 'daemon.catalog') return unknownDaemon ? null : catalog;
      assert.equal(method, 'agent.cell.get');
      assert.deepEqual(params, { name: agent.uri });
      if (finishDuringFinal) {
        finishDuringFinal();
        await new Promise(done => setImmediate(done));
      }
      if (link?.finalRead) return link.finalRead();
      return { ok: !link?.failedFinal, cell: cell('final') };
    },
    page, initialSession: { catalog: missing ? null : catalog },
    count: key => key === name ? count : 0,
  };
  const results = link?.results ?? {};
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
  }).finally(() => { delete run.tick; });
  assert.equal(page.listenerCount('request'), 0);
  assert.ok((left || displaced || recheck || duringMarker || atClick) && stopped);
  assert.equal(session.listenerCount('Network.requestWillBeSent'), 0);
  assert.equal(session.listenerCount('Performance.metrics'), 0);
  assert.equal(results.action, 'PASS');
  if (navigation) return results;
  if (link) {
    assert.equal(results.recovery, 'PASS');
    return results.outcome;
  }
  assert.equal(results.outcome, 'PASS');
  return results.recovery;
}

test('F18.02 follows the verified empty library to the same Agent without selecting the run tab by hand', async () => {
  const navigation = { clicks: [] };
  const result = await inspect(true, ['original'], [], { navigation });
  assert.deepEqual(result, { action: 'PASS', outcome: 'PASS', recovery: 'PASS' });
  assert.deepEqual(navigation.clicks, ['资料库', '运行设置', '平台接入']);
});

for (const [name, split, matches] of [
  ['the complete title and description in one state', {}, true],
  ['a description from a different panel', { separate: true }, false],
  ['a hidden instruction', { hidden: true }, false],
  ['duplicate instructions', { duplicate: true }, false],
  ['a different action', { text: '请在账户设置中选择资料库。' }, false],
  ['the settings button in another region', { outside: true }, false],
]) test('F18.02 checks ' + name, async () => {
  const navigation = { clicks: [] };
  const result = await inspect(true, ['original'], [], { navigation, split });
  assert.equal(result.recovery, matches ? 'PASS' : 'FAIL');
  assert.equal(navigation.clicks.includes('运行设置'), matches);
});

for (const [label, change, link, expected] of [
  ['wrong destination tab', { wrongTab: true }, {}, 'FAIL'],
  ['read only before the click', {}, { started: 295 }, 'BLOCKED'],
  ['untrusted click', {}, { noClick: true }, 'BLOCKED'],
  ['unrelated target', {}, { other: 'edit' }, 'BLOCKED'],
  ['changed version', {}, { change: (scope, row) => { if (scope === 'edit') row.revision++; } }, 'FAIL'],
]) test('F18.02 cannot confirm a link with ' + label, async () => {
  const navigation = { clicks: [], ...change };
  const result = await inspect(true, ['original'], [], { link, navigation });
  assert.equal(result.recovery, expected);
  if (expected === 'BLOCKED') assert.equal(result.outcome, 'BLOCKED');
  assert.equal(navigation.clicks.filter(label => label === '运行设置').length, 1);
  assert.ok(!navigation.clicks.includes('运行'));
});

for (const hint of ['资料库未配置', '暂无权限访问资料库', '资料读取失败', '资料库暂不可用。']) {
  test('F18.02 refuses an empty state combined with ' + hint, async () => {
    const navigation = { clicks: [] };
    const result = await inspect(true, ['original'], [], { navigation, message: hint });
    assert.equal(result.recovery, 'FAIL');
    assert.ok(!navigation.clicks.includes('运行设置'));
  });
}

test('F18.02 does not infer a successful empty-library navigation from the unavailable hint', async () => {
  const navigation = { clicks: [] };
  const result = await inspect(false, [], [], { navigation });
  assert.equal(result.recovery, 'PASS');
  assert.deepEqual(navigation.clicks, ['资料库', '设置', '编辑资料', '运行', '平台接入']);
});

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
  ['short empty title despite an enabled settings action', ['original'], [], { emptyTitle: '暂无资料' }, 'FAIL'],
  ['disabled settings action', ['original'], [], { disabled: true }, 'FAIL'],
  ['a first read can finish on the active page after the placeholder', [{ status: 200, slow: true }], [], {}, 'PASS'],
  ['a completed prefetch is valid', ['original'], [], {}, 'PASS'],
  ['the first response cannot confirm a screen left earlier', [delayed], [], {}, 'BLOCKED'],
  ['a failure after leaving keeps priority', [{ ...delayed, onLeave: 'error' }], [], {}, 'FAIL'],
  ['a refresh after leaving cannot prove the settings link', ['original', delayed], [], {}, 'BLOCKED'],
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

for (const [label, link, verdict] of [
  ['matching platform and model across views', {}, 'PASS'],
  ['contradictory platform', { title: 'other' }, 'FAIL'],
  ['contradictory model', { mismatch: true }, 'FAIL'],
  ['panel evidence absent', { missing: 'panel' }, 'BLOCKED'],
  ['slow panel still open', { slow: 'panel' }, 'PASS'],
  ['slow editor still open', { slow: 'edit' }, 'PASS'],
  ['first panel response after navigation', { afterPanel: 'panel' }, 'BLOCKED'],
  ['failed final response with matching data', { failedFinal: true }, 'FAIL'],
  ['unrelated editor request', { other: 'edit' }, 'BLOCKED'],
  ['unresolved edit response', { pending: 'edit' }, 'BLOCKED'],
  ['panel refresh while waiting for the edit button', { before: 'waiting', missing: 'edit' }, 'BLOCKED'],
  ['panel request on hover completed after the click', { before: 'hover', slow: 'hover', missing: 'edit' }, 'BLOCKED'],
  ['panel request event delivered after the click', { lag: true, missing: 'edit' }, 'BLOCKED'],
  ['editor read on the click after hover', { before: 'hover', slow: 'hover' }, 'PASS'],
  ['failed hover response with a good editor', { before: 'hover', wrongMethod: 'hover' }, 'FAIL'],
  ['unconfirmed click', { noClick: true }, 'BLOCKED'],
  ['unknown editor start time', { started: -1 }, 'BLOCKED'],
  ['ambiguous boundary', { started: 300 }, 'BLOCKED'],
  ['synchronous editor read despite negative clock skew', { started: 300.0001, wallTime: 299.974 }, 'PASS'],
  ['late hover despite wall clock skew', { lag: true, missing: 'edit', hoverWallTime: 301 }, 'BLOCKED'],
  ['another timestamp cannot mark the editor', { otherMark: true }, 'BLOCKED'],
  ['missing browser request', { noEvent: 'edit' }, 'BLOCKED'],
  ['extra browser request', { extra: 'edit' }, 'BLOCKED'],
  ['another frame cannot prove the editor', { lag: true, subframe: 'hover', missing: 'edit' }, 'BLOCKED'],
  ['wrong method', { wrongMethod: 'panel' }, 'FAIL'],
  ['wrong method with a pending read', { wrongMethod: 'edit', pending: 'panel' }, 'FAIL'],
]) test('F18.02 separate views: ' + label, async () => {
  assert.equal(await inspect(false, [], [], { link }), verdict);
});

for (const conflict of [true, false]) {
  test('F18.02 interrupted editor and failed cleanup' + (conflict ? ' after a conflict' : ' without a conflict'), async () => {
    const results = {};
    const interrupt = { label: '运行', error: new Error('page closed') };
    const cleanup = new Error('session closed');
    const onDetach = vi.fn(() => { throw cleanup; });
    const onDispose = vi.fn();
    const change = (scope, cell) => { if (conflict && scope === 'edit') cell.revision++; };
    const finalRead = vi.fn();
    const link = { interrupt, results, change, onDetach, onDispose, finalRead };
    await assert.rejects(inspect(false, [], [], { link }), error => error === cleanup || error === interrupt.error);
    assert.equal(results.outcome, conflict ? 'FAIL' : undefined);
    assert.equal(finalRead.mock.calls.length, 0);
    assert.equal(run.browser.page.listenerCount('request'), 0);
    assert.equal(onDetach.mock.calls.length, 1);
    assert.equal(onDispose.mock.calls.length, 1);
  });
}

for (const [label, stage] of [['资料库', 'panel'], ['编辑资料', 'panel'], ['运行', 'edit']]) {
  for (const conflict of [true, false]) {
    test('F18.02 interrupts at ' + label + (conflict ? ' after a revision conflict' : ' without a conflict'), async () => {
      const results = {};
      const finalRead = vi.fn();
      const interrupt = { label, error: new Error('page closed') };
      const change = (scope, c) => { if (conflict && scope === stage) c.revision += 1; };
      const link = { change, interrupt, results, finalRead };
      await assert.rejects(inspect(false, [], [], { link }), error => error === interrupt.error);
      assert.equal(results.outcome, conflict ? 'FAIL' : undefined);
      assert.equal(finalRead.mock.calls.length, 0);
      assert.equal(run.browser.page.listenerCount('request'), 0);
    });
  }
}

for (const stage of ['panel', 'edit']) {
  for (const timing of ['before', 'during']) {
    test('F18.02 retains the ' + stage + ' conflict ' + timing + ' a rejected final read', async () => {
      const finalRead = vi.fn().mockRejectedValue(new Error('IPC unavailable'));
      const link = {
        finalRead, duringFinal: timing === 'during' ? stage : undefined,
        change: (scope, c) => { if (scope === stage) c.revision += 1; },
      };
      assert.equal(await inspect(false, [], [], { link }), 'FAIL');
      assert.equal(finalRead.mock.calls.length, timing === 'during' ? 1 : 0);
    });
  }
}

for (const [label, state] of [
  ['matching reads', {}],
  ['pending read', { pending: 'edit' }],
  ['late matching read', { duringFinal: 'panel' }],
]) test('F18.02 blocks on final read rejection with ' + label, async () => {
  const finalRead = vi.fn().mockRejectedValue(new Error('IPC unavailable'));
  assert.equal(await inspect(false, [], [], { link: { ...state, finalRead } }), 'BLOCKED');
  assert.equal(finalRead.mock.calls.length, 1);
});

test('F18.02 a missing result in a completed final read is a failure', async () => {
  assert.equal(await inspect(false, [], [], { link: { finalRead: async () => undefined } }), 'FAIL');
});

for (const stage of ['panel', 'edit', 'final']) {
  for (const [field, alter] of Object.entries({
    cell: c => { c.cellId = 'different'; },
    revision: c => { c.revision += 1; },
    agent: c => { c.members[0].ref = 'another'; },
    adapter: c => { c.params['cell.members'].alpha.adapter = 'other'; },
    duplicate: c => { c.members.push(c.members[1]); },
    model: c => { c.params['cell.members'][c.members[0].ref].model += '-old'; },
  })) test('F18.02 separate views reject changed ' + field + ' at ' + stage, async () => {
    const change = (scope, c) => { if (scope === stage) alter(c); };
    assert.equal(await inspect(false, [], [], { link: { change } }), 'FAIL');
  });
}

for (const kind of [undefined, 'pi']) {
  test('F18.02 changes only the sample model and preserves the existing harness choice ' + (kind ?? 'unset'), async () => {
    const original = kind ? { kind, model: 'before' } : {};
    const members = [{ ref: 'original', role: 'harness' }, { ref: 'alpha', role: 'adapter' }];
    let cell = {
      cellId: 'bound-cell', revision: 2,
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

for (const split of [undefined, {}]) {
  const label = split ? 'split' : 'single';
  for (const outside of [true, 'another', 'nested']) {
    test('F18.02 refuses a settings action outside its ' + label + ' empty state: ' + outside, async () => {
      const navigation = { clicks: [] };
      const result = await inspect(true, ['original'], [], { navigation, split, outside });
      assert.equal(result.recovery, 'FAIL');
      assert.ok(!navigation.clicks.includes('运行设置'));
    });
  }

  test('F18.02 does not switch to a different button after inspecting the ' + label + ' state', async () => {
    const navigation = { clicks: [] };
    const result = await inspect(true, ['original'], [], { navigation, split, displaced: true });
    assert.equal(result.recovery, 'BLOCKED');
    assert.ok(!navigation.clicks.includes('运行设置'));
  });

  for (const [timing, refresh, verdict] of [
    ['on page', { status: 200, slow: true }, 'PASS'],
    ['on leave', delayed, 'BLOCKED'],
    ['unresolved', pending, 'BLOCKED'],
    ['late error', { status: 200, onLeave: 'error' }, 'FAIL'],
  ]) test('F18.02 ' + label + ' prefetch and refresh ' + timing, async () => {
    const navigation = { clicks: [] };
    const result = await inspect(true, ['original', refresh], [], { navigation, split });
    assert.equal(result.recovery, verdict);
    assert.equal(result.outcome, 'PASS');
    assert.deepEqual(navigation.clicks, verdict === 'PASS' ? ['资料库', '运行设置', '平台接入']
      : ['资料库', '设置', '编辑资料', '运行', '平台接入']);
  });
}

for (const stage of ['panel', 'edit']) test('F18.02 records a ' + stage + ' binding conflict on the empty path', async () => {
  const finalRead = vi.fn();
  const link = { finalRead, change: (scope, cell) => { if (scope === stage) cell.revision++; } };
  const navigation = { clicks: [] };
  const result = await inspect(true, ['original'], [], { navigation, link, split: {} });
  assert.equal(result.outcome, 'FAIL');
  assert.equal(result.recovery, 'FAIL');
  assert.equal(finalRead.mock.calls.length, 0);
});

for (const split of [undefined, {}]) {
  const title = split ? 'split' : 'combined';
  for (const [name, duringView, expected] of [
    ['converges', { status: 200, slow: true }, 'PASS'],
    ['fails', { status: 503 }, 'FAIL'],
    ['never settles', pending, 'BLOCKED'],
    ['completes only on exit', delayed, 'BLOCKED'],
  ]) test('F18.02 refresh starts during ' + title + ' view evaluation and ' + name, async () => {
    const navigation = { clicks: [] };
    const result = await inspect(true, ['original'], [], { navigation, split, duringView });
    assert.equal(result.recovery, expected);
    assert.equal(navigation.clicks.includes('运行设置'), expected === 'PASS');
    assert.equal(navigation.clicks.includes('编辑资料'), expected !== 'PASS');
  });
}

for (const [scope, displaced] of [['panel', true], ['edit', false]]) {
  for (const conflict of [true, false]) {
    test('F18.02 a late ' + scope + ' receipt during cleanup, conflict=' + conflict, async () => {
      const finalRead = vi.fn();
      const navigation = { clicks: [] };
      const change = vi.fn((stage, cell) => { if (conflict && stage === scope) cell.revision++; });
      const link = { lateCell: scope, change, finalRead };
      const result = await inspect(true, ['original'], [], { link, displaced, navigation });
      assert.equal(result.outcome, conflict ? 'FAIL' : 'BLOCKED');
      assert.equal(result.recovery, conflict ? 'FAIL' : 'BLOCKED');
      assert.ok(change.mock.calls.some(([stage]) => stage === scope));
      assert.equal(finalRead.mock.calls.length, 0);
      assert.equal(navigation.clicks.includes('运行设置'), !displaced);
    });
  }
}

for (const split of [undefined, {}]) {
  const label = split ? 'split' : 'single';
  for (const [message, toast, gone] of [
    ['资料读取失败。', false, false], ['资料库读取失败。', true, true],
    ['没有权限查看资料库。', true, false], ['资料库未配置。', false, true],
    ['资料库暂不可用。', true, false], ['资料库已同步。', false, false],
    [null, false, true],
  ]) {
    test('F18.02 recheck the ' + label + ' entry before click: ' + (message ?? 'gone'), async () => {
      const navigation = { clicks: [] };
      const result = await inspect(true, ['original'], [], {
        navigation, split, recheck: { message, toast, gone },
      });
      assert.equal(result.recovery, message ? 'FAIL' : 'BLOCKED');
      assert.equal(result.outcome, 'BLOCKED');
      assert.ok(!navigation.clicks.includes('运行设置'));
    });
  }
}

for (const split of [undefined, {}]) {
  const layout = split ? 'split' : 'single';
  for (const [phase, target, expected] of [
    ['duringMarker', delayed, 'BLOCKED'],
    ['duringMarker', { status: 503 }, 'FAIL'],
    ['atClick', delayed, 'BLOCKED'],
    ['atClick', { status: 200, onLeave: 'error' }, 'FAIL'],
    ['atClick', pending, 'BLOCKED'],
  ]) test('F18.02 ' + layout + ' refresh at ' + phase + ' / ' + expected + ' / ' + String(target.onLeave), async () => {
    const navigation = { clicks: [] };
    const results = await inspect(true, ['original'], [], { navigation, split, [phase]: target });
    assert.equal(results.recovery, expected);
    assert.equal(results.outcome, 'BLOCKED');
    if (phase === 'duringMarker') assert.ok(!navigation.clicks.includes('运行设置'));
  });

  for (const [timing, verdict] of [
    [{ sent: 20, finish: 299 }, 'PASS'], [{ sent: 20, finish: 300 }, 'BLOCKED'],
    [{ sent: 20, finish: 301 }, 'BLOCKED'], [{ finish: null }, 'BLOCKED'],
    [{ noTiming: true }, 'BLOCKED'], [{ sent: 400, finish: 450 }, 'BLOCKED'],
  ]) test('F18.02 ' + layout + ' completed by the trusted click ' + JSON.stringify(timing), async () => {
    const navigation = { clicks: [] };
    const result = await inspect(true, [{ ...timing, status: 200, envelope: {} }], [], { navigation, split });
    assert.equal(result.recovery, verdict);
  });

  for (const transient of ['资料库未配置。', '没有权限查看资料库。', '资料库暂不可用。', '资料库已同步。']) {
    test('F18.02 ' + layout + ' retains a contradictory first frame during refresh ' + transient, async () => {
      const navigation = { clicks: [] };
      const result = await inspect(true, ['original', { status: 200, slow: true }], [], { navigation, split, transient });
      assert.equal(result.recovery, 'FAIL');
      assert.ok(!navigation.clicks.includes('运行设置'));
    });
  }
}

for (const split of [undefined, {}]) {
  const layout = split ? 'split' : 'single';
  for (const [phase, options] of [
    ['pending refresh', { firstTabs: 'both' }], ['before click', { recheck: { tabs: 'both' } }],
  ]) test('F18.02 rejects simultaneous tabs on a ' + layout + ' empty page during ' + phase, async () => {
    const navigation = { clicks: [] };
    const result = await inspect(true, ['original', { status: 200, slow: true }], [], { navigation, split, ...options });
    assert.equal(result.recovery, 'FAIL');
    assert.ok(!navigation.clicks.includes('运行设置'));
  });
  for (const change of [{ firstTabs: 'none', loading: true }, { disabled: true }]) {
    test('F18.02 waits for the ' + layout + ' empty page during ' + JSON.stringify(change), async () => {
      const navigation = { clicks: [] };
      const result = await inspect(true, ['original', { status: 200, slow: true }], [], {
        navigation, split, transition: true, ...change,
      });
      assert.equal(result.recovery, 'PASS');
      assert.deepEqual(navigation.clicks, ['资料库', '运行设置', '平台接入']);
    });
  }
  test('F18.02 the ' + layout + ' button can recover one frame after the receipt', async () => {
    const navigation = { clicks: [] };
    const result = await inspect(true, ['original'], [], { navigation, split, disabled: true, transition: true });
    assert.equal(result.recovery, 'PASS');
    assert.deepEqual(navigation.clicks, ['资料库', '运行设置', '平台接入']);
  });
  for (const [reason, first, atClick, later, verdict] of [
    ['exchanged response IDs', [
      { status: 200, envelope: {}, headers: { 'x-mobe-request-id': 'receipt-2' } },
      { status: 200, envelope: {}, headers: { 'x-mobe-request-id': 'receipt-1' } },
    ], null, [], 'BLOCKED'],
    ['missing timing for another read', ['original'], { ...delayed, noTiming: true }, [], 'BLOCKED'],
    ['failed read without timing', ['original'], { status: 503, noTiming: true }, [], 'FAIL'],
    ['missing timing after leaving', ['original'], null, [{ status: 200, envelope: {}, noTiming: true }], 'BLOCKED'],
    ['missing response event', [{ status: 200, envelope: {}, noResponse: true }], null, [], 'BLOCKED'],
    ['wrong request identifier', [{ status: 200, envelope: {}, timedId: 'different' }], null, [], 'BLOCKED'],
    ['reused request identifier', ['original', { status: 200, envelope: {}, receipt: 'receipt-1' }], null, [], 'BLOCKED'],
    ['valid later read', ['original'], null, ['original'], 'PASS'],
  ]) test('F18.02 binds every ' + layout + ' page receipt to timing: ' + reason, async () => {
    const navigation = { clicks: [] };
    const result = await inspect(true, first, later, { navigation, split, atClick });
    assert.equal(result.recovery, verdict);
  });
}

for (const split of [undefined, {}]) {
  const layout = split ? 'split' : 'single';
  for (const missing of ['missing', 'unknownDaemon']) {
    for (const both of [true, false]) test('F18.02 ' + layout + ' ' + missing + ' both tabs=' + both, async () => {
      const navigation = { clicks: [] };
      const result = await inspect(true, ['original'], [], {
        [missing]: true, firstTabs: both ? 'both' : undefined, navigation, split,
      });
      assert.equal(result.recovery, both ? 'FAIL' : 'BLOCKED');
      assert.ok(!navigation.clicks.includes('运行设置'));
    });
  }
  for (const [scenario, recheck, expected] of [
    ['title only', { titleOnly: true }, 'FAIL'],
    ['title without a control', { titleOnly: true, gone: true }, 'FAIL'],
    ['additional loose title', { message: '暂无资料' }, 'FAIL'],
    ['additional loose direction', { message: '请在运行设置中选择资料库。' }, 'FAIL'],
    ['another complete message', { message: '暂无资料，请在运行设置中选择资料库。' }, 'FAIL'],
    ['only the control disappears', { gone: true }, 'BLOCKED'],
  ]) test('F18.02 keeps the ' + layout + ' recheck when ' + scenario, async () => {
    const navigation = { clicks: [] };
    const result = await inspect(true, ['original'], [], { navigation, split, recheck });
    assert.equal(result.recovery, expected);
    assert.equal(result.outcome, 'BLOCKED');
    assert.ok(!navigation.clicks.includes('运行设置'));
  });
}
