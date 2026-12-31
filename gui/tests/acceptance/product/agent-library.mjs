/** F18.02. Check real panel state with a synthetic model name and an isolated channel. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { button, product } from './journey.mjs';
import { agents, edit, panel, tab } from './agent-setup.mjs';
import { binding, channel, sentinel } from './channel-fixture.mjs';
import { accessNames, accessReceipt, originalAccess, panelAccess, libraryMode, libraryRequest, libraryResult, libraryView, observeSecret } from './library-evidence.mjs';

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

async function openEditor(control) {
  const marker = await control.evaluateHandle(button => {
    let clicked = null;
    const record = event => {
      if (event.isTrusted) clicked ??= performance.timeOrigin + performance.now();
    };
    button.addEventListener('click', record, true);
    return {
      stop() {
        button.removeEventListener('click', record, true);
        return clicked;
      },
    };
  });
  let clicked;
  try {
    await control.click();
  } finally {
    try {
      clicked = await marker.evaluate(handle => handle.stop());
    } finally {
      await marker.dispose();
    }
  }
  return clicked;
}

async function inspect({ page, fixture, count, initialSession, ipc }, { check, block }) {
  const catalog = (await initialSession)?.catalog;
  const mode = libraryMode(await ipc('daemon.catalog'), catalog);
  const reads = [];
  const expected = { model, platform: channel };
  const origin = new URL(page.url()).origin;
  const bindings = [];
  const confirmed = async after => {
    const matches = ({ request, valid }) => {
      if (!valid) return false;
      if (after === undefined) return true;
      const started = request.timing().startTime;
      return Number.isFinite(after) && after > 0 && Number.isFinite(started) && started > after;
    };
    for (let attempt = 0; attempt <= 20; attempt++) {
      if (bindings.some(item => item.valid === false)) return false;
      if (bindings.some(matches) && bindings.every(item => item.valid)) return true;
      if (attempt < 20) await delay(50);
    }
    return false;
  };
  const listen = request => {
    if (request.method() !== 'POST' || request.frame() !== page.mainFrame()) return;
    const cell = request.url() === origin + '/daemon/request/agent.cell.get';
    if (!cell && request.url() !== origin + '/daemon/request/' + method) return;
    let params;
    try {
      params = request.postDataJSON();
    } catch {
      params = null;
    }
    if (cell) {
      if (![fixture.agent.agentId, fixture.agent.uri].includes(params?.name)) return;
      const item = { request, valid: null };
      bindings.push(item);
      capture(request, catalog).then(
        read => { item.valid = accessReceipt(fixture, expected, read); },
        () => { item.valid = false; },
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
    for (const key of ['adapter.start', 'agent.start', 'agent.cell.update']) assert.equal(count(key), 0);
  };
  let view, atView;
  page.on('request', listen);
  try {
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
    await check('recovery', async () => {
      const stale = await refusal.count() > 0;
      await tab(info, '资料库').click();
      if (mode === 'unavailable') await refusal.first().waitFor();
      await delay(180);
      const deadline = performance.now() + 8500;
      for (let attempt = 0; ; attempt += 1) {
        atView = reads.slice();
        view = { ...await info.evaluate(libraryView), stale };
        if (mode !== 'available' || view.error || view.ready || view.empty && (view.loading || atView.some(read => !read.pending))) break;
        if (attempt >= 85 || performance.now() >= deadline) break;
        await delay(100);
      }
      await safe();
      assert.equal(count(method), reads.length);
      assert.notEqual(libraryResult(mode, fixture.agent, reads, view, atView), 'FAIL');
    });
    await check('outcome', async () => {
      await tab(info, '设置').click();
      const clicked = await openEditor(button(info, '编辑资料'));
      const region = edit(page);
      await tab(region, '运行').click();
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
      const editorConfirmed = await confirmed(clicked);
      const final = await ipc('agent.cell.get', { name: fixture.agent.uri });
      assert.ok(final?.ok === true && originalAccess(fixture, expected, final.cell));
      await safe();
      const receipts = bindings.map(item => item.valid);
      assert.ok(!receipts.includes(false));
      if (!panelConfirmed || !editorConfirmed || receipts.includes(null)) {
        block('outcome', 'Missing original binding evidence from the panel or editor');
        return;
      }
      console.log('F18.02 proof platform=matched model=matched credential=masked together=' + together);
    });
  } finally {
    page.off('request', listen);
    try {
      if (view) await check('recovery', async () => {
        assert.equal(count(method), reads.length);
        await safe();
        const verdict = libraryResult(mode, fixture.agent, reads, view, atView);
        console.log('F18.02 proof library=' + (mode ?? 'unknown') + ' reads=' + reads.length + ' status=' + verdict.toLowerCase());
        if (verdict === 'BLOCKED') block('recovery', 'Missing catalog, fresh hint or original library read');
        else assert.equal(verdict, 'PASS');
      });
    } finally {
      await guard.evaluate(watch => watch.stop());
      await guard.dispose();
    }
  }
}

await product('F18.02', steps => agents(browser => inspect(browser, steps), { ...binding, seed }));
