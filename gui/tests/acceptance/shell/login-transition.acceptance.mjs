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

test('first login follows the daemon transition in the original view without a spurious failure', { timeout: 120_000 }, async () => {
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
      await page.getByRole('button', { name: '去登录', exact: true }).click();
      const start = page.getByRole('button', { name: '登录 mobe', exact: true });
      await start.waitFor();
      const view = await page.evaluateHandle(() => {
        const observation = { failures: [] };
        new MutationObserver(() => {
          const reason = document.body.innerText.match(/无法读取授权回执|暂时无法读取账号信息|无法连接本机服务|加载失败/)?.[0];
          if (reason && !observation.failures.includes(reason)) observation.failures.push(reason);
        }).observe(document.body, { subtree: true, childList: true, characterData: true });
        return observation;
      });
      await start.click();
      await page.getByText('为 mobe 配置 AI 引擎', { exact: true }).waitFor();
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
});
