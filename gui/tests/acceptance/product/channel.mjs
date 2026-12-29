import assert from 'node:assert/strict';
import { once } from 'node:events';
import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { launchBrowser } from '../support/browser.mjs';
import {
  assertPrivateHandoff, assertPrivateHandoffPath, captureProcess, launch, waitForStartup,
} from '../support/cli.mjs';
import { CONNECTED_READY } from '../support/home.mjs';
import { freePort } from '../support/ipc-proxy.mjs';
import { settings } from './desktop.mjs';
import { checkChannel } from './channel-probe.mjs';

const root = process.argv[2];
const executable = join(root, 'bin', 'mobe');
const deadline = Date.now() + Number(process.env.MOBE_CHANNEL_TIMEOUT_MS || 150_000);
let context;
let port;
let host;
let hostExit;
let stopping = false;

async function terminate(child) {
  for (const [signal, milliseconds] of [['SIGTERM', 10_000], ['SIGKILL', 3_000]]) {
    if (child.exitCode !== null || child.signalCode !== null) return;
    child.kill(signal);
    try {
      await once(child, 'exit', { signal: AbortSignal.timeout(milliseconds) });
      return;
    } catch (error) {
      if (error.name !== 'AbortError') throw error;
    }
  }
  throw new Error('channel host did not exit');
}

function stopHost() {
  if (host) {
    hostExit = terminate(host);
    host = undefined;
  }
  return hostExit;
}

async function open() {
  await stopHost();
  if (stopping) throw new Error('channel probe stopped');
  host = launch(executable, ['gui', '--no-open', '--json', '--port', port], {
    detached: false,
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

async function check(browser) {
  context = await browser.newContext();
  context.setDefaultTimeout(15_000);
  port = String(await freePort());
  const page = await open();
  await writeFile(join(root, 'desktop-ready'), '', { flag: 'wx' });
  if (process.env.CHECK_CHANNEL === '1') await checkChannel(root, await updates(page), async () => updates(await open()));
}

const browser = await launchBrowser();
let cancel;
const timeout = new Promise((_, reject) => {
  cancel = () => reject(new Error('channel probe timeout'));
});
const timer = setTimeout(cancel, Math.max(0, deadline - Date.now()));
process.once('SIGTERM', cancel);
try {
  await Promise.race([check(browser), timeout]);
} finally {
  stopping = true;
  clearTimeout(timer);
  process.off('SIGTERM', cancel);
  const cleanup = await Promise.allSettled([stopHost(), browser.close()]);
  for (const result of cleanup) if (result.status === 'rejected') throw result.reason;
}
