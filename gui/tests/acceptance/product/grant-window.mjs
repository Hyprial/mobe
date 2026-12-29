/** F20.05. Keep the recipient's original desktop window open across the provider's decision. */
import assert from 'node:assert/strict';
import { join } from 'node:path';
import { launchBrowser } from '../support/browser.mjs';
import { delay, PYTHON, REPO_ROOT, run as execute, waitFor } from '../support/home.mjs';
import { bar, button, inBrowser } from './journey.mjs';

const [owner, recipient] = process.argv.slice(2);
const facts = { action: 'BLOCKED', outcome: 'BLOCKED', recovery: 'BLOCKED' };
const row = (page, label) => page.locator('.services-row').filter({ hasText: label });
const run = async (step, test) => {
  try {
    await test();
    facts[step] = 'PASS';
    return true;
  } catch (error) {
    const source = error.stack.match(/grant-window\.mjs:(\d+):/);
    console.error('window', step, error.name, source?.[1] ?? 'unknown');
    if (error instanceof assert.AssertionError || error.name === 'TimeoutError' ||
        error.message.startsWith('timed out waiting for ')) facts[step] = 'FAIL';
    return false;
  }
};

async function stillAvailable(phase) {
  const { stdout } = await execute(PYTHON, ['contract/e2e/product/_grant_checks.py', 'revoke'],
    { cwd: REPO_ROOT, timeout: 24000 });
  const replies = JSON.parse(stdout);
  assert.deepEqual(replies, [true, true, true]);
  console.error('window', phase, 'both recipients and named connection echo');
}

async function proof(provider, viewer) {
  const { page, ipc, count } = provider;
  const other = viewer.page;
  await button(bar(other), '服务').click();
  await other.getByRole('tab', { name: '共享给我', exact: true }).click();
  await button(bar(page), '服务').click();
  const list = async () => (await ipc('service.grants')).granted.filter(item => item.effective);
  const common = row(page, 'team-grant');
  const remaining = row(page, 'direct-grant');
  const original = row(other, 'team-grant');
  const dialog = page.getByRole('dialog', { name: '撤销服务授权' });
  const begin = async () => {
    await button(common, '撤销').click();
    await dialog.waitFor();
    assert.match(await dialog.innerText(), /team-grant/);
    assert.match(await dialog.innerText(), /其他授权仍有效/);
  };
  page.setDefaultTimeout(18000);
  other.setDefaultTimeout(18000);
  const before = await list();
  assert.equal(before.length, 2);
  const shared = before.filter(entry => entry.service?.name === 'team-grant');
  const retained = before.filter(entry => entry.service?.name === 'direct-grant');
  assert.equal(shared.length, 1);
  assert.equal(retained.length, 1);
  assert.notEqual(shared[0].grantId, retained[0].grantId);
  if (!await run('action', async () => {
    await waitFor(async () => {
      if (await original.first().isVisible()) return true;
      await button(other, '刷新').first().click();
      await delay(900);
      return false;
    }, 'recipient has the shared grant', 25000);
    await button(remaining, '撤销').waitFor();
    await begin();
    await button(dialog, '取消').click();
    await dialog.waitFor({ state: 'hidden' });
    assert.equal(count('service.revoke'), 0);
    assert.deepEqual(await list(), before);
    await stillAvailable('cancelled');
    assert.equal(count('service.revoke'), 0);
  })) return;
  await run('recovery', async () => {
    const attempts = count('service.revoke');
    await begin();
    await page.context().setOffline(true);
    try {
      await Promise.all([
        page.waitForEvent('requestfailed', r => r.url().endsWith('/service.revoke')),
        button(dialog, '确认撤销').click(),
      ]);
      await delay(650);
      assert.deepEqual(await list(), before);
      assert.equal(await page.getByText(/已撤销授权|撤销成功/).count(), 0);
      assert.ok(await dialog.isVisible() || await page.getByRole('alert').count() > 0);
    } finally {
      await page.context().setOffline(false);
      if (await dialog.isVisible()) await button(dialog, '取消').click();
    }
    await page.waitForFunction(() => navigator.onLine);
    await button(page, '刷新').first().click();
    await button(common, '撤销').waitFor();
    await button(remaining, '撤销').waitFor();
    assert.deepEqual(await list(), before);
    await stillAvailable('reconnected');
    assert.equal(count('service.revoke'), attempts + 1);
    assert.equal(await page.getByText(/已撤销授权|撤销成功/).count(), 0);
  });
  await run('outcome', async () => {
    await button(page, '刷新').first().click();
    await begin();
    const attempts = count('service.revoke');
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith('/service.revoke')),
      button(dialog, '确认撤销').click(),
    ]);
    assert.equal(response.status(), 200);
    const { ok, result } = await response.json();
    assert.ok(ok && result?.revoked === true);
    assert.equal(result.grantId, shared[0].grantId);
    assert.equal(count('service.revoke'), attempts + 1);
    await waitFor(async () => (await list()).length === 1, 'authoritative removal', 10000);
    assert.deepEqual(await list(), retained);
    await button(remaining, '撤销').waitFor();
    await waitFor(async () => {
      await button(other, '刷新').first().click();
      await delay(500);
      const grants = (await viewer.ipc('service.grants')).received;
      return !grants.some(item => item.effective && item.service?.name === 'team-grant') &&
        await original.locator('button:visible').count() === 0;
    }, 'recipient refresh without usable grant', 25000);
  });
}

assert.equal(process.env.MOBE_NETWORK_ISOLATED, '1');
const browser = await launchBrowser();
const visit = (root, callback) => inBrowser({
  root, browser, socket: join(root, 'state', 'daemon.sock'), visit: callback,
});
try {
  await visit(owner, a => visit(recipient, b => proof(a, b)));
} finally {
  await browser.close();
}
console.log(JSON.stringify(facts));
