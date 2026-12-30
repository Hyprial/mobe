/** F18.02. Check real panel state with a synthetic model name and an isolated channel. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { button, product } from './journey.mjs';
import { agents, edit, panel, tab } from './agent-setup.mjs';
import { binding, channel, sentinel } from './channel-fixture.mjs';
import { accessNames, panelAccess, libraryMode, libraryRequest, libraryResult, observeSecret } from './library-evidence.mjs';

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
  return fixture;
}

async function capture(request) {
  const response = await request.response();
  if (!response) return { status: null };
  const status = response.status();
  if (status !== 200) return { status };
  try {
    return { status, body: await response.json() };
  } catch {
    return { status };
  }
}

function accessRows(region, title) {
  return region.locator('section.agent-edit__group:visible').filter({
    has: region.page().getByRole('heading', { name: title, exact: true }),
  }).locator('.ui-list-row__text:visible');
}

async function inspect({ page, fixture, count, initialSession, ipc }, { check, block }) {
  const mode = libraryMode(await ipc('daemon.catalog'), (await initialSession)?.catalog);
  const reads = [];
  const expected = { model, platform: channel };
  const origin = new URL(page.url()).origin;
  const listen = request => {
    if (request.method() !== 'POST' || request.frame() !== page.mainFrame() ||
      request.url() !== origin + '/daemon/request/' + method) return;
    let params;
    try {
      params = request.postDataJSON();
    } catch {
      params = null;
    }
    if (!libraryRequest(fixture.agent, params)) {
      reads.push({ params, status: null });
      return;
    }
    const slot = reads.push({ params, pending: true }) - 1;
    capture(request).then(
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
    let together = false;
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
    });
    const refusal = page.locator('.toast-host .toast-text:visible').filter({ hasText: /^资料库暂不可用。$/ });
    await check('recovery', async () => {
      const stale = await refusal.count() > 0;
      await tab(info, '资料库').click();
      const empty = info.getByText('暂无资料，请在运行设置中选择资料库。', { exact: true }).filter({ visible: true });
      const incomplete = info.getByText('还没有资料', { exact: true }).filter({ visible: true });
      if (mode === 'unavailable') await refusal.first().waitFor();
      await delay(180);
      if (mode === 'available') {
        const deadline = performance.now() + 8500;
        try {
          await empty.first().waitFor({ timeout: 8500 });
          for (let i = 0; i < 85 && performance.now() < deadline && reads.every(read => read.pending); i += 1) {
            await delay(100);
          }
        } catch (error) {
          if (error.name !== 'TimeoutError') throw error;
        }
      }
      atView = reads.slice();
      view = {
        loading: await info.getByText('正在读取资料', { exact: true }).filter({ visible: true }).count() > 0,
        settingsLink: await button(info, '运行设置').isVisible() && await button(info, '运行设置').isEnabled(),
        stale, unavailable: await refusal.count(), empty: await empty.count(),
        selected: await tab(info, '资料库').getAttribute('aria-selected') === 'true',
        settings: await tab(info, '设置').getAttribute('aria-selected') === 'true',
        ready: await info.getByRole('list', { name: '资料库' }).isVisible() ||
          await page.getByText(/资料库已同步/).first().isVisible(),
        error: await incomplete.count() > 0 || await page.getByText(/资料读取失败/).filter({ visible: true }).count() > 0,
      };
      await safe();
      assert.equal(count(method), reads.length);
      assert.notEqual(libraryResult(mode, fixture.agent, reads, view, atView), 'FAIL');
    });
    await check('outcome', async () => {
      await tab(info, '设置').click();
      await button(info, '编辑资料').click();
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
      console.log('F18.02 proof platform=matched model=matched credential=masked together=' + together);
      if (!together) block('outcome', 'Platform and model observed separately, no joint credentials view');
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
