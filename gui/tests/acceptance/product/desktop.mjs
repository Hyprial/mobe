import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { readFile, writeFile } from 'node:fs/promises';
import { launchBrowser } from '../support/browser.mjs';
import {
  assertPrivateHandoff, assertPrivateHandoffPath, captureProcess, launch, stopChild, waitForStartup,
} from '../support/cli.mjs';
import { startRealDaemon } from '../support/daemon.mjs';
import { cleanEnvironment, CONNECTED_READY, MOBE, withRoot } from '../support/home.mjs';
import { errors } from 'playwright-core';
import { freePort } from '../support/ipc-proxy.mjs';

export async function checkDesktop(code, exercise, setup) {
  const { cases, token, sha, batch } = JSON.parse(process.env.MOBE_PRODUCT_REQUEST);
  assert.deepEqual(Object.keys(cases), [code]);
  assert.equal(resolve(process.env.MOBE_BIN), MOBE);
  const checks = Object.fromEntries(cases[code].map(key => [key, 'BLOCKED']));
  const env = { MOBE_SERVICE_AUTOINSTALL: '0', MOBE_DAEMON_AUTOSTART: '0' };
  await withRoot('desk-', async root => {
    const daemon = await startRealDaemon(root, { env });
    let host;
    let browser;
    try {
      const fixture = await setup?.(daemon.socketPath);
      browser = await launchBrowser();
      const context = await browser.newContext({ colorScheme: 'light', viewport: { width: 1366, height: 900 } });
      context.setDefaultTimeout(15_000);
      const port = String(await freePort());
      const open = async () => {
        if (host) await stopChild(host);
        host = launch(MOBE, ['gui', '--no-open', '--json', '--port', port], {
          env: { ...cleanEnvironment(root), ...env, MOBE_GUI_BACKEND_DRIVER: 'daemon' },
          stdio: ['ignore', 'pipe', 'pipe'],
        });
        const { payload, line } = await waitForStartup(host, captureProcess(host));
        assert.equal(payload.mode, 'normal');
        assert.equal(payload.backend_driver, 'daemon');
        assert.equal(payload.live_source, false);
        await assertPrivateHandoffPath(root, payload.handoff_path);
        const url = (await readFile(payload.handoff_path, 'utf8')).trim();
        assertPrivateHandoff(payload, line, payload.handoff_path, url);
        const page = await context.newPage();
        await page.goto(url, { waitUntil: 'domcontentloaded' });
        return page;
      };
      const page = await open();
      await page.locator(CONNECTED_READY).waitFor();
      try {
        await exercise(page, checks, fixture, open);
      } catch (error) {
        if (!(error instanceof errors.TimeoutError)) throw error;
        if (!Object.values(checks).includes('FAIL')) checks.action = 'FAIL';
      }
    } finally {
      await browser?.close();
      if (host) await stopChild(host);
      await stopChild(daemon.child);
    }
  });
  await writeFile(process.env.MOBE_PRODUCT_RESULTS, JSON.stringify({
    token, sha, batch, results: { [code]: checks },
  }), { flag: 'wx' });
}

export async function settings(page) {
  await page.getByRole('button', { name: '我的账号' }).click();
  await page.getByRole('menu', { name: '账号' }).getByRole('button', { name: '用户设置' }).click();
}
