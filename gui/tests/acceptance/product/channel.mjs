import assert from 'node:assert/strict';
import { once } from 'node:events';
import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { chatPage, launchBrowser, recentConversation } from '../support/browser.mjs';
import {
  assertPrivateHandoff, assertPrivateHandoffPath, captureProcess, launch, waitForStartup,
} from '../support/cli.mjs';
import { CONNECTED_READY } from '../support/home.mjs';
import { freePort } from '../support/ipc-proxy.mjs';
import { settings } from './desktop.mjs';
import { checkDeferral } from './defer-probe.mjs';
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

async function defer(page, group) {
  const chat = chatPage(page);
  await checkDeferral(root, {
    before: () => updates(page),
    async check(_stage, version) {
      const check = page.getByRole('button', { name: '检查更新', exact: true });
      if (!await check.isVisible()) return null;
      await check.click();
      const available = page.getByText(new RegExp('有可用更新.*' + version.replaceAll('.', '[.]') + '(?![.0-9])')).first();
      const other = page.getByText(/检查更新失败|已是最新版本|当前版本高于所选轨道/).first();
      await available.or(other).first().waitFor();
      return available.isVisible();
    },
    async leave() {
      await page.getByRole('button', { name: '返回用户设置', exact: true }).click();
      await recentConversation(page, group).click();
      await chat.getByText('升级前的群消息', { exact: true }).first().waitFor();
    },
    async send() {
      await chat.getByRole('textbox', { name: '发消息', exact: true }).fill('暂缓更新后继续聊天');
      await chat.getByRole('button', { name: '发送', exact: true }).click();
      await chat.getByText('暂缓更新后继续聊天', { exact: true }).first().waitFor();
    },
  });
}

async function check(browser) {
  context = await browser.newContext();
  context.setDefaultTimeout(15_000);
  port = String(await freePort());
  const page = await open();
  await writeFile(join(root, process.env.MOBE_DEFER_GROUP ? 'defer-ready' : 'desktop-ready'), '', { flag: 'wx' });
  const channel = process.env.CHECK_CHANNEL === '1';
  if (channel) await checkChannel(root, await updates(page), async () => updates(await open()));
  if (process.env.MOBE_DEFER_GROUP) await defer(page, process.env.MOBE_DEFER_GROUP);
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
