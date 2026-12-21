/**
 * Decision record (GUI rework P2):
 * - Contacts opens the shared Agent panel. Removing an adapter in the Cell members editor
 *   changes only the draft until the user confirms a revision-checked publish.
 * - Drop actual daemon replies to exercise readback after a committed removal, a rebind
 *   to the same Agent, and a rebind to another Agent. Refresh must never replay the write.
 *   A same-Agent rebind requires a new explicit publish using the refreshed revision.
 * - Read Cell revisions and adapter ownership independently over the isolated daemon's IPC.
 *   Keep a spare adapter so the original Agent can open the adapter picker after a takeover
 *   and verify the occupied row names the new holder.
 * - Seed the adapter and its spare after `prepareDaemonHome` and before starting the daemon.
 */

import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { launchBrowser, openContacts } from '../support/browser.mjs';
import {
  startActualGui,
  stopChild,
  terminateGuiAndCheck,
} from '../support/cli.mjs';
import {
  ipcCall,
  startRealDaemon,
} from '../support/daemon.mjs';
import {
  CONNECTED_READY,
  driverEnabled,
  fileDigest,
  prepareDaemonHome,
  prepareRoot,
  recordNotRun,
  waitFor,
  withRoot,
} from '../support/home.mjs';

async function runLarkUnbindBrowser(gui, daemon, evidenceDir, { adapter, expectedId, expectedName, thirdName, bindViaCell }) {
  const browser = await launchBrowser();
  const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
  page.setDefaultTimeout(20_000);
  const { expected, third } = daemon.actors;
  const { proxy, upstreamPath } = daemon;
  const observed = [];
  const screenshots = {};
  const writes = () => proxy.posts.filter(({ method }) => method === 'agent.cell.update');
  const readCell = async (name) => (await ipcCall(upstreamPath, 'agent.cell.get', { name })).cell;
  const readBinding = async () => {
    const { adapters } = await ipcCall(upstreamPath, 'adapter.list', {});
    const row = adapters.find(({ name }) => name === adapter);
    assert.ok(row, 'the Lark adapter must remain configured');
    return row.agent ?? null;
  };
  const editor = page.getByRole('region', { name: `编辑 ${expectedName}`, exact: true });
  const platforms = editor.getByRole('region', { name: '平台接入', exact: true });
  const empty = platforms.getByText('还没有平台接入', { exact: true });
  const review = editor.getByRole('heading', { name: '发布前确认', exact: true });
  const publish = editor.getByRole('button', { name: '发布', exact: true });
  const unknown = editor.getByRole('alert').filter({ hasText: '发布结果未知' });
  const openAgent = async (name, platform) => {
    await openContacts(page);
    await page.locator('[data-contacts-group="agents"]').getByRole('button')
      .filter({ has: page.getByText(name, { exact: true }) }).click();
    const panel = page.getByRole('complementary', { name, exact: true });
    const fact = panel.locator('dl > div').filter({ has: page.getByText('平台接入', { exact: true }) });
    await fact.getByText(platform, { exact: true }).waitFor();
    const text = await panel.innerText();
    assert.ok(!text.includes(expected) && !text.includes(third), 'the Agent panel should use display names');
    return panel;
  };
  const draftRemoval = async () => {
    const start = writes().length;
    const before = await readCell(expected);
    assert.equal(await readBinding(), expected);
    const panel = await openAgent(expectedName, adapter);
    await panel.getByRole('button', { name: '编辑资料', exact: true }).click();
    await editor.getByRole('tab', { name: '平台接入', exact: true }).click();
    await platforms.getByRole('button').filter({ hasText: adapter }).click();
    const dialog = page.getByRole('dialog', { name: `平台接入 ${adapter}`, exact: true });
    await dialog.getByRole('button', { name: '移除成员', exact: true }).click();
    await empty.waitFor();
    await editor.getByRole('button', { name: '检查并发布', exact: true }).click();
    await review.waitFor();
    assert.equal(writes().length, start, 'draft and review must not send a write');
    assert.deepEqual(await readCell(expected), before, 'draft and review must leave the persisted Cell alone');
    assert.equal(await readBinding(), expected);
    return { start, revision: before.revision };
  };
  const assertWrites = (start, revisions) => {
    const writesForScenario = writes().slice(start);
    assert.deepEqual(writesForScenario.map(({ params }) => params.expectedRevision), revisions);
    for (const { params } of writesForScenario) {
      assert.equal(params.name, expectedId);
      assert.ok(Array.isArray(params.members));
      assert.ok(!params.members.some(({ ref }) => ref === adapter));
    }
  };
  const record = async (scenario, { start, revision }, revisions, expectedRevision, owner) => {
    const cell = await readCell(expected);
    const binding = await readBinding();
    assert.equal(cell.revision, expectedRevision, scenario);
    assert.equal(binding, owner, scenario);
    assert.equal(cell.members.some(({ ref }) => ref === adapter), owner === expected, scenario);
    assertWrites(start, revisions);
    observed.push({ scenario, beforeRevision: revision, afterRevision: cell.revision,
      publishedRevisions: revisions, unbindRequests: revisions.length, binding });
  };
  const publishAndRefresh = async ({ start, revision }, scenario, settled) => {
    daemon.dropScenario = scenario;
    const beforeDrop = proxy.dropped.length;
    proxy.arm();
    await publish.click();
    await unknown.waitFor();
    await publish.waitFor({ state: 'hidden' });
    assertWrites(start, [revision]);
    assert.equal(proxy.dropped.length, beforeDrop + 1);
    assert.equal(proxy.dropped[beforeDrop].response.result.revision, revision + 1);
    const beforeRefresh = proxy.posts.length;
    await unknown.getByRole('button', { name: '刷新', exact: true }).click();
    await unknown.waitFor({ state: 'hidden' });
    await settled.waitFor();
    assert.ok(proxy.posts.slice(beforeRefresh).some(({ method, params }) => (
      method === 'agent.cell.get' && params.name === expectedId
    )), 'refresh must read the edited Cell');
    assertWrites(start, [revision]);
  };
  try {
    await mkdir(evidenceDir, { recursive: true });
    await page.goto(gui.launchUrl, { waitUntil: 'domcontentloaded' });
    await page.locator(CONNECTED_READY).waitFor();

    const normal = await draftRemoval();
    for (const width of [375, 760, 1366]) {
      await page.setViewportSize({ width, height: 900 });
      const path = join(evidenceDir, `lark-unbind-confirm-${width}.png`);
      await review.scrollIntoViewIfNeeded();
      await page.screenshot({ path });
      screenshots[width] = { path, sha256: await fileDigest(path) };
    }
    await publish.click();
    await empty.waitFor();
    const normalPanel = await openAgent(expectedName, '未绑定');
    await normalPanel.getByRole('button', { name: '关闭面板', exact: true }).click();
    await record('normal-success', normal, [normal.revision], normal.revision + 1, null);

    await bindViaCell(upstreamPath, expected);
    const lost = await draftRemoval();
    await publishAndRefresh(lost, 'null', empty);
    await record('lost-response-null', lost, [lost.revision], lost.revision + 1, null);

    await bindViaCell(upstreamPath, expected);
    const same = await draftRemoval();
    await publishAndRefresh(same, 'same', publish);
    const reboundRevision = same.revision + 2;
    await record('lost-response-same', same, [same.revision], reboundRevision, expected);

    await publish.click();
    await empty.waitFor();
    await record('explicit-retry-success', same, [same.revision, reboundRevision], reboundRevision + 1, null);

    await bindViaCell(upstreamPath, expected);
    const drift = await draftRemoval();
    const thirdBefore = await readCell(third);
    await publishAndRefresh(drift, 'third', empty);
    await publish.waitFor({ state: 'hidden' });
    const thirdPanel = await openAgent(thirdName, adapter);
    const thirdAfter = await readCell(third);
    assert.equal(thirdAfter.revision, thirdBefore.revision + 1);
    assert.ok(thirdAfter.members.some(({ ref, role }) => ref === adapter && role === 'adapter'));
    const { agents } = await ipcCall(upstreamPath, 'agent.list', {});
    assert.equal(agents.find(({ uri }) => uri === third)?.displayName, thirdName);
    await thirdPanel.getByRole('button', { name: '关闭面板', exact: true }).click();

    const unboundPanel = await openAgent(expectedName, '未绑定');
    const [adapterList] = await Promise.all([
      page.waitForResponse((response) => new URL(response.url()).pathname === '/daemon/request/adapter.list'),
      unboundPanel.getByRole('button', { name: '编辑资料', exact: true }).click(),
    ]);
    assert.equal(adapterList.status(), 200);
    await adapterList.finished();
    await editor.getByRole('tab', { name: '平台接入', exact: true }).click();
    await platforms.getByRole('button', { name: '＋ 添加平台接入', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: '平台接入 adapter', exact: true });
    const holderScreenshot = join(evidenceDir, 'lark-unbind-third-holder.png');
    await dialog.screenshot({ path: holderScreenshot });
    screenshots.thirdHolder = { path: holderScreenshot, sha256: await fileDigest(holderScreenshot) };
    const occupied = dialog.getByRole('region', { name: '已被占用', exact: true });
    const row = occupied.locator('dl > div').filter({ has: page.getByText(adapter, { exact: true }) });
    const occupiedHolder = await row.locator('dd').innerText();
    assert.equal(occupiedHolder, `已绑定给 ${thirdName}`);
    await record('lost-response-third', drift, [drift.revision], drift.revision + 1, third);

    const evidence = { adapter, expected, third, observed, screenshots, occupiedHolder,
      totalUnbindRequests: writes().length, droppedResponses: proxy.dropped.length };
    await writeFile(join(evidenceDir, 'lark-unbind-e1.json'), `${JSON.stringify(evidence, null, 2)}\n`);
    return evidence;
  } finally {
    await browser.close();
  }
}

test('actual CLI real daemon unbinds Lark through the shared Agent editor', { timeout: 300_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('actual-cli lark-unbind', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('mobe-gui-lark-unbind-', async (root) => {
    let daemon = null;
    let gui = null;
    try {
      await prepareRoot(root);
      await prepareDaemonHome(root);
      const adapter = 'lark-e1-test';
      const gateways = [adapter, 'lark-e1-spare'].map((name, index) => ({
        provider: 'lark',
        name,
        appId: `cli_synthetic_e1_${index}`,
        credentialRef: `lark-${name}`,
        routes: [],
      }));
      await writeFile(join(root, 'home', 'channels.json'), JSON.stringify({ version: 1, gateways }));
      await mkdir(join(root, 'home', 'secrets'), { recursive: true, mode: 0o700 });
      for (const { credentialRef } of gateways) {
        await writeFile(
          join(root, 'home', 'secrets', `${credentialRef}.json`),
          JSON.stringify({ appSecret: 'isolated-synthetic-e1-secret' }),
          { mode: 0o600 },
        );
      }
      const bindViaCell = async (upstreamPath, actor) => {
        const current = await ipcCall(upstreamPath, 'agent.cell.get', { name: actor });
        const cell = current.cell;
        const memberData = { ...(cell.params['cell.members'] ?? {}) };
        memberData[adapter] = { adapter };
        await ipcCall(upstreamPath, 'agent.cell.update', {
          name: actor,
          expectedRevision: cell.revision,
          members: [
            ...cell.members.filter((member) => member.ref !== adapter),
            { ref: adapter, role: 'adapter' },
          ],
          params: { ...cell.params, 'cell.members': memberData },
        });
      };
      daemon = await startRealDaemon(root, {
        throughProxy: true,
        prepareHome: false,
        dropMethod: 'agent.cell.update',
        armAfterMethod: '__manual_only__',
        onDrop: async (_record, upstreamPath) => {
          const actor = daemon?.dropScenario === 'same'
            ? daemon.actors.expected
            : daemon?.dropScenario === 'third'
              ? daemon.actors.third
              : null;
          if (actor !== null) {
            await bindViaCell(upstreamPath, actor);
          }
        },
      });
      await waitFor(async () => {
        try {
          return (await ipcCall(daemon.upstreamPath, 'ping', {})).phase === 'serving';
        } catch {
          return false;
        }
      }, 'real daemon serving phase', 30_000);
      const createdExpected = await ipcCall(daemon.upstreamPath, 'agent.create', { name: 'lark-e1-old' });
      const createdThird = await ipcCall(daemon.upstreamPath, 'agent.create', { name: 'lark-e1-third' });
      const thirdName = 'Lark-Takeover-Agent';
      await ipcCall(daemon.upstreamPath, 'agent.rename', { name: createdThird.agent.uri, displayName: thirdName });
      daemon.actors = {
        expected: createdExpected.agent.uri,
        third: createdThird.agent.uri,
      };
      daemon.dropScenario = 'none';
      await bindViaCell(daemon.upstreamPath, daemon.actors.expected);
      gui = await startActualGui({ root, driver: 'daemon' });
      const evidenceDir = process.env.MOBE_LARK_EVIDENCE_DIR
        ?? join(tmpdir(), `gui-rel-d-lark-e1-${process.pid}`);
      const evidence = await runLarkUnbindBrowser(gui, daemon, evidenceDir, {
        adapter,
        expectedId: createdExpected.agent.agentId ?? daemon.actors.expected,
        expectedName: 'lark-e1-old',
        thirdName,
        bindViaCell,
      });
      assert.deepEqual(evidence.observed.map((entry) => [entry.scenario, entry.unbindRequests]), [
        ['normal-success', 1],
        ['lost-response-null', 1],
        ['lost-response-same', 1],
        ['explicit-retry-success', 2],
        ['lost-response-third', 1],
      ]);
      assert.equal(evidence.droppedResponses, 3);
      await terminateGuiAndCheck(gui, { daemon });
      process.stdout.write(`PASS actual-cli lark-unbind evidence=${evidenceDir}\n`);
    } finally {
      if (gui !== null && gui.child.exitCode === null) await stopChild(gui.child);
      if (daemon !== null && daemon.proxy !== null) await daemon.proxy.close();
      if (daemon !== null) await stopChild(daemon.child);
    }
  });
});
