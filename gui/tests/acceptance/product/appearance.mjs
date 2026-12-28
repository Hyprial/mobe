/**
 * #3114 F32.01. Exercise the installed CLI and its packaged UI with an isolated
 * real daemon. Theme changes must be reversible before save. An immediate
 * preference write cannot satisfy the cancel path, even when reload works.
 * Use product-only discovery; the regular acceptance suite is unchanged.
 */
import assert from 'node:assert/strict';
import { readFile, writeFile } from 'node:fs/promises';
import { launchBrowser } from '../support/browser.mjs';
import {
  assertPrivateHandoff, assertPrivateHandoffPath, captureProcess, launch, stopChild, waitForStartup,
} from '../support/cli.mjs';
import { startRealDaemon } from '../support/daemon.mjs';
import { cleanEnvironment, CONNECTED_READY, MOBE, withRoot } from '../support/home.mjs';
import { freePort } from '../support/ipc-proxy.mjs';

const request = JSON.parse(process.env.MOBE_PRODUCT_REQUEST);
assert.deepEqual(Object.keys(request.cases), ['F32.01']);
const checks = Object.fromEntries(request.cases['F32.01'].map(key => [key, 'BLOCKED']));

async function openAppearance(page) {
  await page.getByRole('button', { name: '我的账号' }).click();
  await page.getByRole('menu', { name: '账号' }).getByRole('button', { name: '用户设置' }).click();
  await page.getByRole('button', { name: /^外观/ }).click();
  const choices = page.getByRole('radiogroup', { name: '外观' });
  await choices.waitFor();
  return choices;
}

async function reload(page) {
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.locator(CONNECTED_READY).waitFor();
}

async function verify(page) {
  const theme = () => page.locator('html').getAttribute('data-theme');
  const initial = await theme();
  assert.equal(initial, 'light');
  const select = async () => {
    const choices = await openAppearance(page);
    await choices.getByText('深色', { exact: true }).click();
    assert.ok(await choices.getByRole('radio', { name: '深色' }).isChecked());
  };
  await select();
  checks.action = 'PASS';
  const cancel = page.getByRole('button', { name: '取消', exact: true });
  const canCancel = await cancel.isVisible();
  checks.cancel = canCancel ? 'PASS' : 'FAIL';
  if (canCancel) await cancel.click();
  await reload(page);
  checks.recovery = canCancel && await theme() === initial ? 'PASS' : 'FAIL';
  await select();
  const save = page.getByRole('button', { name: '保存', exact: true });
  const canSave = await save.isVisible();
  checks.save = canSave ? 'PASS' : 'FAIL';
  if (canSave) await save.click();
  await reload(page);
  const persisted = await theme() === 'dark';
  await page.getByRole('button', { name: '我的账号' }).click();
  const menu = page.getByRole('menu', { name: '账号' });
  await menu.waitFor();
  const menuDark = await theme() === 'dark';
  await menu.getByRole('button', { name: '用户设置' }).click();
  await page.getByRole('button', { name: /^外观/ }).click();
  const checked = await page.getByRole('radio', { name: '深色' }).isChecked();
  checks.reopen = persisted && checked ? 'PASS' : 'FAIL';
  checks.outcome = persisted && checked && menuDark && await theme() === 'dark' ? 'PASS' : 'FAIL';
}

await withRoot('product-appearance-', async root => {
  const daemon = await startRealDaemon(root);
  let host;
  let browser;
  try {
    host = launch(MOBE, ['gui', '--no-open', '--json', '--port', String(await freePort())], {
      env: { ...cleanEnvironment(root), MOBE_GUI_BACKEND_DRIVER: 'daemon' },
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    const { payload, line } = await waitForStartup(host, captureProcess(host));
    assert.equal(payload.mode, 'normal');
    assert.equal(payload.backend_driver, 'daemon');
    assert.equal(payload.live_source, false);
    await assertPrivateHandoffPath(root, payload.handoff_path);
    const url = (await readFile(payload.handoff_path, 'utf8')).trim();
    assertPrivateHandoff(payload, line, payload.handoff_path, url);
    browser = await launchBrowser();
    const page = await browser.newPage({ colorScheme: 'light', viewport: { width: 1366, height: 900 } });
    page.setDefaultTimeout(15_000);
    await page.goto(url, { waitUntil: 'domcontentloaded' });
    await page.locator(CONNECTED_READY).waitFor();
    await verify(page);
  } finally {
    await browser?.close();
    if (host) await stopChild(host);
    await stopChild(daemon.child);
  }
});
const { token, sha, batch } = request;
await writeFile(process.env.MOBE_PRODUCT_RESULTS, JSON.stringify({
  token, sha, batch, results: { 'F32.01': checks },
}), { flag: 'wx' });
