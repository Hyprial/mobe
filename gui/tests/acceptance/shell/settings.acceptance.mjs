/**
 * Decision record (M1/S1/S3/S4 browser acceptance, 2026-11-05..2026-11-22)
 * - Enters Settings through the ordinary account menu (`我的账号` -> the `用户设置`
 *   button of the `账号` menu), never a page-level test capability. (GUI rework F,
 *   2026-12-09: the trigger was `我的账号与 Agent 设置菜单` and 用户设置 a menu item.)
 * - The page's account entry is awaited as 「账号登录」 or 「账号」 (GUI rework P4 layer D, 2026-12-09): the
 *   sign-in block shows only while signed out or unconfirmed; signed in, the 账号 group holds 账号与登录.
 * - Reads dispatched method names, parameters, and the pinned `/daemon/session`
 *   catalog from the wire and asserts all Settings dispatches are read-only
 *   for both `contract-mock` (`success`) and `daemon` (`empty`).
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { assertSettingsReadOnly } from '../support/assertions.mjs';
import { launchBrowser } from '../support/browser.mjs';
import {
  startActualGui,
  stopChild,
  terminateGuiAndCheck,
} from '../support/cli.mjs';
import { startRealDaemon } from '../support/daemon.mjs';
import {
  CONNECTED_READY,
  driverEnabled,
  exists,
  prepareRoot,
  recordNotRun,
  waitFor,
  withRoot,
} from '../support/home.mjs';

async function runSettingsBrowser(handoffPath, launchUrl, origin, secrets = []) {
  const browser = await launchBrowser();
  const methodRequests = [];
  const sessionBodies = [];
  const errors = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
    page.setDefaultTimeout(20_000);
    page.on('pageerror', (error) => errors.push(error.message));
    page.on('request', (request) => {
      const url = new URL(request.url());
      if (url.origin !== origin || !url.pathname.startsWith('/daemon/request/')) return;
      methodRequests.push({
        method: decodeURIComponent(url.pathname.slice('/daemon/request/'.length)),
        body: request.postData() ?? '',
        headers: request.headers(),
      });
    });
    page.on('response', (response) => {
      const url = new URL(response.url());
      if (url.origin !== origin || url.pathname !== '/daemon/session') return;
      sessionBodies.push(response.json().catch(() => null));
    });
    await page.goto(launchUrl, { waitUntil: 'domcontentloaded' });
    await page.locator(CONNECTED_READY).waitFor();
    await waitFor(async () => !(await exists(handoffPath)), 'consumed handoff removal', 10_000);
    await page.getByRole('button', { name: '我的账号' }).click();
    await page.getByRole('menu', { name: '账号' }).getByRole('button', { name: '用户设置' }).click();
    await page.getByRole('heading', { level: 1, name: '用户设置' }).waitFor();

    await page.getByRole('region', { name: /^(账号登录|账号)$/ }).first().waitFor();
    const sessionCatalog = (await Promise.all(sessionBodies)).filter(Boolean).at(-1);
    assert.ok(sessionCatalog, 'the Settings page must retain the pinned session catalog');
    const requestHeaders = methodRequests.map((entry) => entry.headers);
    const requests = methodRequests.map((entry) => ({
      method: entry.method,
      params: entry.body === '' ? null : JSON.parse(entry.body),
    }));
    const storage = await page.evaluate(() => ({
      local: Object.entries(localStorage),
      session: Object.entries(sessionStorage),
      cookie: document.cookie,
      text: document.body.textContent ?? '',
    }));
    assert.equal(storage.cookie, '');
    assert.equal(JSON.stringify(storage).includes('Bearer '), false);
    for (const secret of secrets) assert.equal(JSON.stringify(storage).includes(secret), false);
    assert.equal(requestHeaders.every((entry) => (entry.authorization ?? null) === null), true);
    assert.equal(JSON.stringify(requestHeaders).includes('Bearer '), false);
    for (const secret of secrets) assert.equal(JSON.stringify(requestHeaders).includes(secret), false);
    assert.deepEqual(errors, []);
    return {
      requests,
      catalogMethods: sessionCatalog.catalog.methods,
      requestCount: requests.length,
    };
  } finally {
    await browser.close();
  }
}

test('actual CLI Settings reads are wired and read-only for both drivers', { timeout: 420_000 }, async () => {
  const evidence = [];
  const requested = process.env.MOBE_SETTINGS_DRIVERS?.split(',').filter(Boolean);
  const allCases = [
    { driver: 'contract-mock', scenario: 'success' },
    { driver: 'daemon', scenario: 'empty' },
  ];
  const cases = [];
  for (const entry of allCases) {
    if (!driverEnabled(entry.driver)) {
      recordNotRun(`settings-reads ${entry.driver}/${entry.scenario}`, 'filtered by MOBE_ACCEPTANCE_DRIVERS');
      continue;
    }
    if (requested !== undefined && !requested.includes(entry.driver)) {
      recordNotRun(`settings-reads ${entry.driver}/${entry.scenario}`, 'filtered by MOBE_SETTINGS_DRIVERS');
      continue;
    }
    cases.push(entry);
  }
  if (cases.length === 0) return;
  for (const { driver, scenario } of cases) {
    await withRoot(`mobe-gui-settings-${driver}-`, async (root) => {
      let daemon = null;
      let gui = null;
      try {
        await prepareRoot(root);
        if (driver === 'daemon') daemon = await startRealDaemon(root);
        gui = await startActualGui({ root, driver, scenario });
        const result = await runSettingsBrowser(
          gui.handoffPath, gui.launchUrl, gui.origin, gui.secrets,
        );
        const methods = new Set(result.requests.map((entry) => entry.method));
        assert.ok(methods.has('onboarding.status'), `${driver} Settings did not read the account status`);
        assertSettingsReadOnly(result);
        evidence.push({
          driver,
          scenario,
          requests: result.requests,
          buildDigest: gui.buildDigest,
        });
        await terminateGuiAndCheck(gui, { daemon });
        process.stdout.write(
          `PASS settings-reads ${driver} methods=${[...methods].sort().join(',')}\n`,
        );
      } finally {
        if (gui !== null && gui.child.exitCode === null) await stopChild(gui.child);
        if (daemon !== null) await stopChild(daemon.child);
      }
    });
  }
  assert.equal(evidence.length, cases.length);
  assert.ok(evidence.length >= 1);
  if (evidence.length === 2) assert.equal(evidence[0].buildDigest, evidence[1].buildDigest);
});

test('platform details distinguish live events and restricted history in Contract Mock', {
  timeout: 180_000, skip: !driverEnabled('contract-mock') && 'requires the contract-mock driver',
}, async () => {
  await withRoot('mobe-history-', async root => {
    await prepareRoot(root);
    const gui = await startActualGui({ root, driver: 'contract-mock', scenario: 'success' });
    let browser;
    try {
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
      page.setDefaultTimeout(12_000);
      const methods = [];
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      page.on('request', request => {
        const url = new URL(request.url());
        if (url.origin === gui.origin && url.pathname.startsWith('/daemon/request/')) {
          methods.push(decodeURIComponent(url.pathname.split('/').at(-1)));
        }
      });
      await page.goto(gui.launchUrl);
      await page.locator(CONNECTED_READY).waitFor();
      await page.getByRole('button', { name: /^设备(?:：|$)/ }).first().click();
      await page.getByRole('list', { name: '设备列表' }).getByRole('button', { name: / 的设置$/ }).first().click();
      await page.locator('.device-page').getByRole('button', { name: '平台接入' }).click();
      const trigger = page.getByRole('button', { name: /飞书 · lark-example/ });
      for (const width of [1440, 390]) {
        await page.setViewportSize({ width, height: 844 });
        if ((await trigger.getAttribute('aria-expanded')) !== 'true') await trigger.click();
        const detail = page.locator('.platform-row__detail');
        await detail.getByText('在线', { exact: true }).waitFor();
        await detail.getByText('有会话的历史消息无法读取', { exact: true }).waitFor();
        await detail.getByText(/机器人是否仍在会话中.*历史消息读取权限/).waitFor();
        assert.ok(await detail.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
        await trigger.click();
      }
      assert.ok(methods.includes('adapter.list'));
      assert.deepEqual(methods.filter(name => /^adapter\.(start|stop|reload|authorization\.begin)$/.test(name)), []);
      assert.deepEqual(errors, []);
      await browser.close();
      browser = null;
      await terminateGuiAndCheck(gui, { daemon: null });
    } finally {
      await browser?.close();
      if (gui.child.exitCode === null) await stopChild(gui.child);
    }
  });
});
