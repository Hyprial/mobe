/** F18.02. Check real panel state with a synthetic model name and an isolated channel. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { delay } from '../support/home.mjs';
import { button, product } from './journey.mjs';
import { agents, edit, panel, tab } from './agent-setup.mjs';
import { binding, channel, sentinel } from './channel-fixture.mjs';
import {
  accessNames, accessReceipt, originalAccess, panelAccess, libraryMode, libraryRequest, libraryResult,
  libraryView, observeSecret, receiptId,
} from './library-evidence.mjs';

const model = 'library-model-test';
const method = 'agent.library.list';

async function seed(ipc) {
  const fixture = await binding.seed(ipc);
  const name = fixture.agent.uri;
  const { cell } = await ipc('agent.cell.get', { name });
  const current = cell.params['cell.members'];
  const harness = current[name];
  assert.equal(cell.members.filter(row => row.role === 'harness' && row.ref === name).length, 1);
  await ipc('agent.cell.update', {
    name, expectedRevision: cell.revision, members: cell.members,
    params: { ...cell.params, 'cell.members': { ...current, [name]: { ...harness, model } } },
  });
  const saved = (await ipc('agent.cell.get', { name })).cell;
  assert.equal(saved.params['cell.members'][name].model, model);
  assert.equal(saved.params['cell.members'][name].kind, harness?.kind);
  assert.equal(saved.params['cell.members'][channel].adapter, channel);
  const reference = { cellId: saved.cellId, revision: saved.revision };
  assert.ok(originalAccess({ ...fixture, reference }, { platform: channel, model }, saved));
  return { ...fixture, reference };
}

async function capture(request, catalog) {
  const response = await request.response();
  if (!response) return { status: null };
  const status = response.status();
  if (status !== 200) return { status };
  const expectedDigest = request.headers()['x-mobe-catalog-digest'] || catalog?.digest;
  const headers = response.headers();
  const digest = headers['x-mobe-catalog-digest'];
  if (expectedDigest && digest !== expectedDigest) return { status };
  try {
    const requestIdHeader = headers['x-mobe-request-id'];
    return { status, body: await response.json(), requestIdHeader, expectedDigest, digest };
  } catch {
    return { status };
  }
}

function accessRows(region, title) {
  return region.locator('section.agent-edit__group:visible').filter({
    has: region.page().getByRole('heading', { name: title, exact: true }),
  }).locator('.ui-list-row__text:visible');
}

function contradictsEmpty(view) {
  return view.error || view.refused || view.unconfigured || view.unavailable || view.inlineUnavailable ||
    view.ready || view.selected && view.settings || view.empty && view.loading;
}

async function observeEditor(page, endpoint, original) {
  const session = await page.context().newCDPSession(page);
  const title = 'edit-' + randomUUID();
  let count = 0, clicked, latest;
  const library = new URL('/daemon/request/' + method, endpoint).href;
  const requests = new Map();
  const settledAtClick = (atView, allReads) => {
    if (!Number.isFinite(clicked) || clicked <= 0 || !atView.length) return false;
    const reads = allReads ?? atView;
    const timing = new Map();
    for (const [id, { sent, finished, main, receipt }] of requests) {
      if (!allReads && sent > clicked) continue;
      if (!id || !main || !receipt || timing.has(receipt) || !Number.isFinite(sent) || sent <= 0 ||
          !Number.isFinite(finished) || sent >= finished) return false;
      timing.set(receipt, { sent, finished });
    }
    if (timing.size !== reads.length) return false;
    return reads.every(read => {
      const id = receiptId(read);
      if (read.requestIdHeader && read.requestIdHeader !== id) return false;
      const event = timing.get(id);
      timing.delete(id);
      return event && (atView.includes(read) ? event.finished < clicked : event.sent > clicked);
    });
  };
  try {
    const { frameTree } = await session.send('Page.getFrameTree');
    await session.send('Network.enable');
    await session.send('Performance.enable');
    session.on('Network.responseReceived', ({ requestId, response }) => {
      const read = requests.get(requestId);
      if (read) read.receipt = Object.entries(response.headers).find(([key]) => key.toLowerCase() === 'x-mobe-request-id')?.[1];
    });
    session.on('Network.loadingFinished', ({ requestId, timestamp }) => {
      const read = requests.get(requestId);
      if (read) read.finished = timestamp;
    });
    session.on('Network.requestWillBeSent', ({ frameId, requestId, request, timestamp }) => {
      if (request.method === 'POST' && request.url === library) {
        requests.set(requestId, { sent: timestamp, main: frameId === frameTree.frame.id });
        return;
      }
      if (frameId !== frameTree.frame.id || request.method !== 'POST' || request.url !== endpoint) return;
      let params;
      try {
        params = JSON.parse(request.postData);
      } catch {
        return;
      }
      if (!original(params)) return;
      count++;
      if (Number.isFinite(timestamp)) latest = Math.max(latest ?? 0, timestamp);
    });
    session.on('Performance.metrics', event => {
      if (event.title === title) clicked ??= event.metrics.find(metric => metric.name === 'Timestamp')?.value;
    });
  } catch (error) {
    await session.detach();
    throw error;
  }
  return {
    settledAtClick,
    async open(control, ready = () => true) {
      const marker = await control.evaluateHandle((button, title) => {
        const record = event => {
          if (event.isTrusted) console.timeStamp(title);
        };
        button.addEventListener('click', record, true);
        return { stop: () => button.removeEventListener('click', record, true) };
      }, title);
      try {
        if (!ready()) return false;
        await control.click();
        return true;
      } finally {
        try {
          await marker.evaluate(handle => handle.stop());
        } finally {
          await marker.dispose();
        }
      }
    },
    matches: size => size === count && Number.isFinite(clicked) && clicked > 0 && latest > clicked,
    close: () => session.detach(),
  };
}

async function releaseObservers(guard, editor) {
  try {
    await guard.evaluate(watch => watch.stop());
  } finally {
    try {
      await editor?.close();
    } finally {
      await guard.dispose();
    }
  }
}

async function inspect({ page, fixture, count, initialSession, ipc }, { check, block }) {
  const catalog = (await initialSession)?.catalog;
  const mode = libraryMode(await ipc('daemon.catalog'), catalog);
  const reads = [];
  const expected = { model, platform: channel };
  const origin = new URL(page.url()).origin;
  const endpoint = origin + '/daemon/request/agent.cell.get';
  const original = params => [fixture.agent.agentId, fixture.agent.uri].includes(params?.name);
  const receipts = [];
  const confirmed = async (view = () => true) => {
    for (let attempt = 0; attempt <= 20; attempt++) {
      if (receipts.includes(false)) return false;
      if (receipts.includes(true) && !receipts.includes(null) && view(receipts.length)) return true;
      if (attempt < 20) await delay(50);
    }
    return false;
  };
  const listen = request => {
    if (request.method() !== 'POST' || request.frame() !== page.mainFrame()) return;
    const cell = request.url() === endpoint;
    if (!cell && request.url() !== origin + '/daemon/request/' + method) return;
    let params;
    try {
      params = request.postDataJSON();
    } catch {
      params = null;
    }
    if (cell) {
      if (!original(params)) return;
      const slot = receipts.push(null) - 1;
      capture(request, catalog).then(
        read => { receipts[slot] = accessReceipt(fixture, expected, read); },
        () => { receipts[slot] = false; },
      );
      return;
    }
    if (!libraryRequest(fixture.agent, params)) {
      reads.push({ params, status: null });
      return;
    }
    const slot = reads.push({ params, pending: true }) - 1;
    capture(request, catalog).then(
      read => { reads[slot] = { params, ...read }; },
      () => { reads[slot] = { params, status: null }; },
    );
  };
  const guard = await page.evaluateHandle(observeSecret, sentinel);
  const safe = async () => {
    assert.equal(await guard.evaluate(watch => watch.exposed()), false);
    for (const key of ['adapter.start', 'agent.start', 'agent.cell.update', 'agent.model.configure', 'agent.create']) {
      assert.equal(count(key), 0);
    }
  };
  let view, atView;
  let following = false, followed = false;
  let editor;
  try {
    editor = await observeEditor(page, endpoint, original);
    page.on('request', listen);
    const info = await panel(page);
    let together = false, panelConfirmed = false;
    await check('action', async () => {
      await info.getByText('平台接入', { exact: true }).waitFor();
      const fields = await info.locator('.agent-panel__facts:visible').evaluate(facts => {
        const visible = node => node.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) &&
          node.getBoundingClientRect().width > 0 && node.getBoundingClientRect().height > 0;
        const value = label => Array.from(facts.querySelectorAll(':scope > div'))
          .filter(row => Array.from(row.querySelectorAll('dt')).some(dt => visible(dt) && dt.innerText.trim() === label))
          .flatMap(row => Array.from(row.querySelectorAll('dd')).filter(visible).map(dd => dd.innerText.trim()));
        return { platform: value('平台接入'), credentials: value('凭据'), model: value('模型') };
      });
      const evidence = panelAccess(expected, fields);
      await safe();
      assert.notEqual(evidence, 'FAIL');
      together = evidence === 'PASS';
      panelConfirmed = await confirmed();
    });
    const refusal = page.locator('.toast-host .toast-text:visible').filter({ hasText: /^资料库暂不可用。$/ });
    let empty = false;
    const observed = await check('recovery', async () => {
      const stale = await refusal.count() > 0;
      await tab(info, '资料库').click();
      if (mode === 'unavailable') await refusal.first().waitFor();
      await delay(180);
      const deadline = performance.now() + 8500;
      for (let attempt = 0; ; attempt += 1) {
        atView = reads.slice();
        view = { ...await info.evaluate(libraryView), stale };
        await safe();
        const settled = atView.length > 0 && reads.length === atView.length &&
          atView.every((read, i) => read === reads[i] && !read.pending);
        if (mode !== 'available' || contradictsEmpty(view) || view.short || view.empty && view.selected && view.settingsLink && settled) break;
        if (attempt >= 85 || performance.now() >= deadline) break;
        await delay(100);
      }
      assert.equal(count(method), reads.length);
      const result = libraryResult(mode, fixture.agent, reads, view, atView);
      const state = view.error ? 'error' : view.refused ? 'restricted' : view.unconfigured ? 'unconfigured' :
        view.ready ? 'populated' : view.loading ? 'loading' : view.unavailable || view.inlineUnavailable ? 'unavailable' :
          view.empty ? 'empty' : 'unknown';
      console.log('F18.02 library observation', { state, reads: reads.length, result });
      assert.notEqual(result, 'FAIL');
      empty = mode === 'available' && result === 'PASS';
      if (mode === 'available' && !empty) block('recovery', 'Library refresh not confirmed on the empty page');
    });
    following = observed && empty;
    const region = edit(page);
    if (following) {
      const arrived = await check('recovery', async () => {
        const sample = await info.evaluateHandle(libraryView, 'settings');
        try {
          const current = await sample.evaluate(value => value.view);
          if (contradictsEmpty(current)) {
            view = current;
            assert.fail('Library recheck contradicted the empty state');
          }
          const link = await sample.getProperty('control');
          try {
            const control = link.asElement();
            const fresh = () => reads.length === atView.length && count(method) === reads.length &&
              atView.every((read, index) => read === reads[index] && !read.pending);
            if (!control || !fresh() || !await editor.open(control, fresh)) {
              block('recovery', 'Empty library settings action changed before the click');
              return;
            }
          } finally {
            await link.dispose();
          }
        } finally {
          await sample.dispose();
        }
        const run = tab(region, '运行');
        await run.waitFor();
        assert.equal(await run.getAttribute('aria-selected'), 'true');
        const verified = await confirmed(editor.matches);
        await safe();
        assert.ok(!receipts.includes(false));
        if (!editor.settledAtClick(atView)) {
          block('recovery', 'Library refresh was not confirmed before opening the editor');
          return;
        }
        if (!verified || !panelConfirmed) {
          block('recovery', 'Missing original Agent binding across the library settings click');
          return;
        }
        followed = true;
        console.log('F18.02 library settings opened the original Agent on the run tab');
      });
      if (!arrived || !followed) {
        if (receipts.includes(false)) await check('outcome', () => assert.fail('Original binding receipt rejected'));
        else block('outcome', 'Could not inspect the original editor after the library settings click');
        return;
      }
    } else {
      console.log('F18.02 library settings navigation BLOCKED without a verified empty library');
    }
    await check('outcome', async () => {
      if (!following) {
        await tab(info, '设置').click();
        await editor.open(button(info, '编辑资料'));
        await tab(region, '运行').click();
      }
      await region.getByText('网关账号（所有 Agent 共用）', { exact: true }).waitFor();
      const row = accessRows(region, 'harness').filter({ has: page.getByText('默认 harness', { exact: true }) });
      const summary = await row.locator('.ui-list-row__subtitle:visible').allInnerTexts();
      await safe();
      await tab(region, '平台接入').click();
      const adapters = accessRows(region, '平台接入');
      const title = await adapters.locator('.ui-list-row__title:visible').allInnerTexts();
      const route = await adapters.locator('.ui-list-row__subtitle:visible').allInnerTexts();
      assert.ok(accessNames(expected, { title, route, summary }));
      await safe();
      const editorConfirmed = await confirmed(editor.matches);
      assert.ok(!receipts.includes(false));
      let final, unavailable = false;
      try {
        final = await ipc('agent.cell.get', { name: fixture.agent.uri });
      } catch (error) {
        if (error instanceof assert.AssertionError) throw error;
        unavailable = true;
      }
      assert.ok(!receipts.includes(false));
      if (!unavailable) assert.ok(final?.ok === true && originalAccess(fixture, expected, final.cell));
      await safe();
      assert.ok(!receipts.includes(false));
      if (unavailable) {
        block('outcome', 'Final binding read unavailable');
        return;
      }
      if (!panelConfirmed || !editorConfirmed || !editor.matches(receipts.length) || receipts.includes(null)) {
        block('outcome', 'Missing original binding evidence from the panel or editor');
        return;
      }
      console.log('F18.02 proof platform=matched model=matched credential=masked together=' + together);
    });
  } catch (error) {
    if (receipts.includes(false)) await check('outcome', () => assert.fail('Original binding receipt rejected'));
    throw error;
  } finally {
    page.off('request', listen);
    try {
      if (view) await check('recovery', async () => {
        assert.equal(count(method), reads.length);
        await safe();
        for (let attempt = 0; following && attempt < 20 && reads.some(read => read.pending); attempt++) await delay(50);
        const evidence = libraryResult(mode, fixture.agent, reads, view, atView);
        const opened = followed && editor.settledAtClick(atView, reads);
        const verdict = mode === 'available' && !opened && evidence === 'PASS' ? 'BLOCKED' : evidence;
        console.log('F18.02 proof library=' + (mode ?? 'unknown') + ' reads=' + reads.length + ' status=' + verdict.toLowerCase());
        assert.notEqual(verdict, 'FAIL');
        if (verdict === 'BLOCKED') {
          block('recovery', 'Missing catalog, fresh hint, original library read or verified settings navigation');
        }
      });
    } finally {
      try {
        await releaseObservers(guard, editor);
      } finally {
        if (receipts.includes(null)) await confirmed();
        if (receipts.includes(false)) {
          const reject = () => assert.fail('Original binding receipt rejected');
          await check('outcome', reject);
          if (following) await check('recovery', reject);
        }
      }
    }
  }
}

await product('F18.02', steps => agents(browser => inspect(browser, steps), { ...binding, seed }));
