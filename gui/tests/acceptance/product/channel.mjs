import assert from 'node:assert/strict';
import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { launchBrowser } from '../support/browser.mjs';
import {
  assertPrivateHandoff, assertPrivateHandoffPath, captureProcess, launch, stopChild, waitForStartup,
} from '../support/cli.mjs';
import { CONNECTED_READY } from '../support/home.mjs';
import { freePort } from '../support/ipc-proxy.mjs';
import { settings } from './desktop.mjs';
import { checkChannel } from './channel-probe.mjs';

const root = process.argv[2];
const executable = join(root, 'bin', 'mobe');
const browser = await launchBrowser();
const context = await browser.newContext();
context.setDefaultTimeout(15_000);
const port = String(await freePort());
let host;

async function open() {
  if (host) await stopChild(host);
  host = launch(executable, ['gui', '--no-open', '--json', '--port', port], {
    env: { ...process.env, MOBE_GUI_BACKEND_DRIVER: 'daemon' },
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
  await page.locator(CONNECTED_READY).waitFor();
  return page;
}

async function updates(page) {
  await settings(page);
  const app = page.getByRole('region', { name: '应用设置' });
  await app.getByRole('button', { name: '更新', exact: true }).click();
  const field = page.locator('#update-track');
  await field.waitFor();
  return { page, field };
}

try {
  const page = await open();
  await writeFile(join(root, 'desktop-ready'), '', { flag: 'wx' });
  if (process.env.CHECK_CHANNEL === '1') await checkChannel(root, await updates(page), async () => updates(await open()));
} finally {
  await browser.close();
  if (host) await stopChild(host);
}
