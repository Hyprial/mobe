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

const root = process.argv[2];
const executable = join(root, 'bin', 'mobe');
const browser = await launchBrowser();
const context = await browser.newContext();
context.setDefaultTimeout(15_000);
const port = String(await freePort());
let host;

async function show() {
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

try {
  const first = await show();
  const initial = await first.field.getAttribute('title');
  const alternative = initial === 'stable' ? 'internal' : 'stable';
  const checkButton = first.page.getByRole('button', { name: '检查更新', exact: true });
  const canCheck = await checkButton.isVisible();
  await change(first, alternative);
  const next = await show();
  const persisted = await next.field.getAttribute('title') === alternative;
  await change(next, initial);
  const final = await show();
  const restored = await final.field.getAttribute('title') === initial;
  await writeFile(join(root, 'channels.json'), JSON.stringify({ persisted, restored, canCheck }), { flag: 'wx' });
} finally {
  await browser.close();
  if (host) await stopChild(host);
}
