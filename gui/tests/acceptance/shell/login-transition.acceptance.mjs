import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import test from 'node:test';
import { launchBrowser } from '../support/browser.mjs';
import { launch, startActualGui, stopChild } from '../support/cli.mjs';
import { ipcCall } from '../support/daemon.mjs';
import {
  cleanEnvironment, driverEnabled, prepareRoot, PYTHON, recordNotRun, REPO_ROOT, waitFor, withRoot,
} from '../support/home.mjs';

test('first login follows the daemon transition in the original view without a spurious failure', { timeout: 120_000 }, () => checkLogin(false));
test('only an explicit retry requests a device page after the issuer recovers', { timeout: 120_000 }, () => checkLogin(true));

async function checkLogin(rejectFirst) {
  if (!driverEnabled('daemon')) {
    recordNotRun('first login', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('gui-first-login-', async (root) => {
    await prepareRoot(root);
    const env = cleanEnvironment(root);
    delete env.MOBE_USER_ID;
    delete env.MOBE_OWNER;
    env.Z2_REPO_ROOT = REPO_ROOT;
    if (rejectFirst) {
      env.Z5_FAIL_FIRST_BEGIN = '1';
      env.Z5_BOOTSTRAP_HOLD = '1';
    }
    await writeFile(join(root, 'home', 'node-id'), `d.${'1'.repeat(32)}\n`, { mode: 0o600 });
    await writeFile(join(root, 'home', 'settings.json'), '{"version":1}', { mode: 0o600 });
    const daemon = launch(PYTHON, ['-B', join(REPO_ROOT, 'tests/integration/daemon_lifecycle/child_entry.py')], {
      env, stdio: 'ignore',
    });
    const read = (method) => ipcCall(join(root, 'state', 'daemon.sock'), method, {});
    let gui;
    let browser;
    try {
      await waitFor(async () => {
        assert.equal(daemon.exitCode, null);
        return (await read('ping').catch(() => null))?.phase === 'bootstrap';
      }, 'ownerless daemon');
      gui = await startActualGui({ root, driver: 'daemon' });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
      const origin = new URL(gui.launchUrl).origin;
      await page.context().route((url) => url.origin !== origin, (route) => route.abort());
      const requests = [];
      const errors = [];
      page.on('pageerror', (error) => errors.push(error.message));
      page.on('request', (request) => {
        const method = new URL(request.url()).pathname.split('/').at(-1);
        if (method.startsWith('auth.')) requests.push(method);
      });
      await page.goto(gui.launchUrl);
      const start = page.getByRole('button', { name: '立即加入', exact: true });
      await start.waitFor();
      assert.equal(await page.locator('.first-use-page button').count(), 1);
      if (rejectFirst) {
        const submitted = () => page.waitForResponse((response) =>
          new URL(response.url()).pathname.endsWith('/auth.login.begin'));
        const [initial] = await Promise.all([submitted(), start.click()]);
        assert.equal((await initial.json()).code, 'IDENTITY_SOURCE_UNAVAILABLE');
        await page.getByText('未能获取授权页，请检查网络或登录服务后重试。', { exact: true }).waitFor();
        const verification = page.getByRole('link', { name: '打开授权页', exact: true });
        assert.equal(await verification.count(), 0);
        const [first] = (await read('onboarding.status')).operations;
        assert.equal(first.state, 'failed');
        const refreshed = page.waitForResponse((response) =>
          new URL(response.url()).pathname.endsWith('/onboarding.status'));
        await page.getByRole('button', { name: '刷新账号状态', exact: true }).click();
        await refreshed;
        assert.deepEqual(requests, ['auth.login.begin']);
        const [retry] = await Promise.all([submitted(), page.getByRole('button', { name: '登录 mobe', exact: true }).click()]);
        assert.equal(retry.status(), 200);
        const { result } = await retry.json();
        assert.notEqual(result.operationId, first.operationId);
        assert.ok(result.verification?.userCode && result.verification.verificationUri);
        await verification.waitFor();
        assert.ok((await verification.getAttribute('href')) === result.verification.verificationUri);
        const status = await read('onboarding.status');
        assert.equal(status.authenticated, false);
        assert.equal(status.operations.find((o) => o.operationId === result.operationId)?.state, 'pending');
        assert.equal(status.operations.find((o) => o.operationId === first.operationId)?.state, 'failed');
        assert.deepEqual(requests.filter((method) => method !== 'auth.operation.get'), ['auth.login.begin', 'auth.login.begin']);
        assert.deepEqual(errors, []);
        return;
      }
      const view = await page.evaluateHandle(() => {
        const observation = { failures: [] };
        new MutationObserver(() => {
          const reason = document.body.innerText.match(/无法读取授权回执|暂时无法读取账号信息|无法连接本机服务|加载失败/)?.[0];
          if (reason && !observation.failures.includes(reason)) observation.failures.push(reason);
        }).observe(document.body, { subtree: true, childList: true, characterData: true });
        return observation;
      });
      const popup = page.waitForEvent('popup', { timeout: 5000 });
      const authorization = page.context().waitForEvent('request', {
        predicate: (request) => request.isNavigationRequest() && new URL(request.url()).origin !== origin,
        timeout: 5000,
      });
      const [opened, request] = await Promise.all([popup, authorization, start.click()]);
      assert.equal(request.frame().page(), opened);
      await page.getByRole('button', { name: '账号与登录', exact: true }).waitFor();
      await page.getByRole('button', { name: '接入 AI', exact: true }).waitFor();
      assert.equal(await page.getByText(/首次设置|继续加入组织|为 mobe 配置 AI 引擎/).count(), 0);
      const status = await read('onboarding.status');
      assert.equal(status.authenticated, true);
      assert.equal(status.deviceReady, true);
      assert.deepEqual(requests.filter((method) => method !== 'auth.operation.get'), ['auth.login.begin']);
      assert.ok(requests.includes('auth.operation.get'));
      assert.deepEqual(await view.jsonValue(), { failures: [] });
      assert.deepEqual(errors, []);
    } finally {
      await browser?.close();
      if (gui) await stopChild(gui.child);
      await stopChild(daemon);
    }
  });
}
