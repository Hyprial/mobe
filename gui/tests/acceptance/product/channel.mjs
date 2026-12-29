import assert from 'node:assert/strict';
import { readFile, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { launchBrowser } from '../support/browser.mjs';
import {
  assertPrivateHandoff, assertPrivateHandoffPath, captureProcess, launch, stopChild, waitForStartup,
} from '../support/cli.mjs';
import { CONNECTED_READY } from '../support/home.mjs';
import { freePort } from '../support/ipc-proxy.mjs';
import { settings } from './desktop.mjs';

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

async function change({ page, field }, track) {
  await field.click();
  await page.getByRole('option', { name: track, exact: true }).click();
  await page.locator('#update-track[title="' + track + '"]:enabled').waitFor();
  await page.getByRole('region', { name: '自动更新' }).getByText(track, { exact: true }).last().waitFor();
  await page.close();
}

async function checkUpdates(page, report) {
  const button = page.getByRole('button', { name: '检查更新', exact: true });
  if (!await button.isVisible()) {
    report.action = 'FAIL';
    return;
  }
  const failure = page.getByText(/检查更新失败|更新检查失败|无法检查更新|无法获取更新/).first();
  const current = page.getByText(/已是最新版本|当前已是最新|当前为最新版本/).first();
  assert.equal(await failure.isVisible(), false);
  await writeFile(join(root, 'offline'), '', { flag: 'wx' });
  await button.click();
  report.action = 'PASS';
  await failure.waitFor();
  await readFile(join(root, 'check-failed'));
  assert.equal(await current.isVisible(), false);
  report.outcome = 'PASS';
  await unlink(join(root, 'offline'));
  await writeFile(join(root, 'retry'), '', { flag: 'wx' });
  const retry = page.getByRole('button', { name: /^(重新检查|重新检查更新|重试)$/ }).first();
  await (await retry.isVisible() ? retry : button).click();
  await current.waitFor();
  await failure.waitFor({ state: 'hidden' });
  await readFile(join(root, 'check-retried'));
  report.recovery = 'PASS';
}

async function checkChannel(page) {
  const first = await updates(page);
  const initial = await first.field.getAttribute('title');
  assert.ok(initial);
  const alternative = initial === 'stable' ? 'internal' : 'stable';
  await change(first, alternative);
  const next = await updates(await open());
  const persisted = await next.field.getAttribute('title') === alternative;
  await change(next, initial);
  const final = await updates(await open());
  const restored = await final.field.getAttribute('title') === initial;
  const report = { '57.6': persisted && restored ? 'PASS' : 'FAIL' };
  try {
    await checkUpdates(final.page, report);
  } catch (error) {
    const key = !report.action ? 'action' : !report.outcome ? 'outcome' : 'recovery';
    report[key] = 'FAIL';
    throw error;
  } finally {
    await writeFile(join(root, 'channels.json'), JSON.stringify(report), { flag: 'wx' });
  }
}

try {
  const page = await open();
  await writeFile(join(root, 'desktop-ready'), '', { flag: 'wx' });
  if (process.env.CHECK_CHANNEL === '1') await checkChannel(page);
} finally {
  await browser.close();
  if (host) await stopChild(host);
}
