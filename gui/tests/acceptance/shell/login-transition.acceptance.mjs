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
    env.Z6_OWNERS = 'journeytest';
    env.Z6_BOUND_USER_ID = '12121314-14a4-4312-a4cd-100111111111';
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
      await page.getByRole('button', { name: '立即加入', exact: true }).click();
      await page.getByRole('button', { name: '去登录', exact: true }).click();
      const start = page.getByRole('button', { name: '登录 mobe', exact: true });
      await start.waitFor();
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
        const [retry] = await Promise.all([submitted(), start.click()]);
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
      await start.click();
      const chat = page.locator('.app-frame[data-shell-page="chat"]');
      await chat.locator('[data-mobe-card="true"][aria-current="true"]').waitFor({ timeout: 20000 });
      await chat.locator('.chat-view__subject-name').waitFor();
      assert.equal(await page.getByRole('heading', { name: '本机模型账号', exact: true }).count(), 0);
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
