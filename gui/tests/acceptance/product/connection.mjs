import { errors } from 'playwright-core';
import { ipcCall } from '../support/daemon.mjs';
import { CONNECTED_READY } from '../support/home.mjs';

const unknown = /查询结果未知|未能读取服务状态/;
const network = /正在等网络|网络需要登录|离线/;
const expired = '登录已失效，请重新登录';

export function readAccount(socketPath) {
  return () => ipcCall(socketPath, 'onboarding.status', {});
}

async function openDevice(page) {
  await page.locator('.app-sidebar').getByRole('button', { name: /^设备(?:：|$)/ }).click();
  const current = page.getByRole('list', { name: '设备列表' })
    .getByRole('listitem').filter({ has: page.getByText('当前', { exact: true }) });
  const gear = current.getByRole('button', { name: / 的设置$/ });
  const name = (await gear.getAttribute('aria-label')).replace(/ 的设置$/, '');
  await gear.click();
  await page.getByRole('region', { name: '状态', exact: true }).waitFor();
  return name;
}

async function readStatus(page, refresh) {
  const target = new URL('/daemon/request/daemon.status', page.url()).href;
  const [response] = await Promise.all([page.waitForResponse(target), refresh.click()]);
  if (!response.ok() || await response.finished()) return null;
  const { result } = await response.json();
  return result?.running === true && result.version ? result : null;
}

async function afterNetwork(page, block, refresh) {
  const restored = await readStatus(page, refresh);
  if (!restored || restored.network) return 'BLOCKED';
  await block.getByText(/^运行中/).first().waitFor();
  const text = await block.innerText();
  return network.test(text) || /检查网络|重新登录|校准时间/.test(text) ? 'FAIL' : 'PASS';
}

async function interrupt(page, block, refresh, diagnosis) {
  const target = new URL('/daemon/request/daemon.status', page.url()).href;
  let dropped = false;
  const drop = route => {
    dropped = true;
    return route.abort('internetdisconnected');
  };
  await page.route(target, drop);
  try {
    await refresh.click();
    await block.getByText(unknown).first().waitFor();
    const text = await block.innerText();
    if (!dropped) return 'BLOCKED';
    if (network.test(text) || /重新登录|运行中/.test(text)) return 'FAIL';
    if (diagnosis && !text.includes('重新打开')) return 'FAIL';
  } catch (error) {
    if (!(error instanceof errors.TimeoutError)) throw error;
    return dropped ? 'FAIL' : 'BLOCKED';
  } finally {
    await page.unroute(target, drop);
  }
  const recovery = await afterNetwork(page, block, refresh);
  if (recovery !== 'PASS') return recovery;
  const text = await block.innerText();
  return unknown.test(text) || text.includes('重新打开') ? 'FAIL' : 'PASS';
}

async function loginRecovery(page, account) {
  if (!await page.getByText(expired, { exact: true }).isVisible()) return 'FAIL';
  const login = page.getByRole('button', { name: '登录', exact: true });
  if (!await login.isVisible() || !await login.isEnabled()) return 'FAIL';
  const next = await account();
  if (!next.authenticated || next.loginExpired) return 'BLOCKED';
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.locator(CONNECTED_READY).waitFor();
  return await page.getByText(expired, { exact: true }).isVisible() ? 'FAIL' : 'PASS';
}

export async function checkCurrent(page, checks, account, open) {
  const initial = await account();
  if (!initial.authenticated) return;
  if (initial.loginExpired) {
    checks['login-expired'] = await loginRecovery(page, account);
    if (checks['login-expired'] !== 'PASS') return;
  }
  const name = await openDevice(page);
  if (name && name !== '这台设备') {
    checks.action = await page.getByRole('heading', { name, exact: true }).isVisible() ? 'PASS' : 'FAIL';
  }
  const block = page.getByRole('region', { name: '状态', exact: true });
  const refresh = block.getByRole('button', { name: '刷新', exact: true });
  await block.getByText(/^运行中/).first().waitFor();
  const status = await readStatus(page, refresh);
  if (!status) return;
  await block.getByText(/^运行中/).first().waitFor();
  const version = block.locator('dt').filter({ hasText: /^版本$/ }).locator('+ dd');
  checks.outcome = await version.innerText() === status.version ? 'PASS' : 'FAIL';
  if (status.network === 'waiting') {
    checks.offline = (await block.innerText()).includes('正在等网络')
      ? await afterNetwork(page, block, refresh) : 'FAIL';
    if (checks.offline !== 'PASS') return;
  } else if (status.network) return;
  checks.recovery = await interrupt(page, block, refresh, false);
  await page.close();
  const next = await open();
  const conflict = next.getByRole('heading', { name: '版本不一致', exact: true });
  await next.locator(CONNECTED_READY).or(conflict).waitFor();
  if (!await conflict.isVisible()) return;
  if (!/同一版本|同一提交/.test(await next.getByRole('alert').innerText())) {
    checks['version-conflict'] = 'FAIL';
    return;
  }
  await next.close();
  const reopened = await open();
  await reopened.locator(CONNECTED_READY).waitFor();
  checks['version-conflict'] = await openDevice(reopened) === name ? 'PASS' : 'FAIL';
}

export async function checkDiagnosis(page, checks, account) {
  const initial = await account();
  if (!initial.authenticated || initial.loginExpired) return;
  await openDevice(page);
  await page.getByRole('button', { name: '运行诊断' }).click();
  await page.getByRole('region', { name: '运行快照' }).waitFor();
  const block = page.getByRole('region', { name: '本机服务' });
  const refresh = block.getByRole('button', { name: '刷新本机服务状态' });
  checks.action = await refresh.isVisible() ? 'PASS' : 'FAIL';
  if (checks.action === 'FAIL') return;
  await block.getByText(/^运行中/).first().waitFor();
  const status = await readStatus(page, refresh);
  if (!status) return;
  if (status.network === 'waiting') {
    await block.getByText(/^运行中/).first().waitFor();
    const text = await block.innerText();
    checks.outcome = text.includes('正在等网络') && text.includes('检查网络')
      && !/重新登录|结果未知/.test(text) ? 'PASS' : 'FAIL';
    checks.recovery = await afterNetwork(page, block, refresh);
    if (checks.recovery !== 'PASS') return;
  } else if (status.network) return;
  checks.unknown = await interrupt(page, block, refresh, true);
}
