import assert from 'node:assert/strict';
import { readFile, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

async function change({ page, field }, track) {
  await field.click();
  await page.getByRole('option', { name: track, exact: true }).click();
  const rejected = page.getByText('更新设置保存失败', { exact: true });
  const unknown = page.getByText('保存结果未知', { exact: true });
  const saved = page.locator('#update-track[title="' + track + '"]:enabled');
  await saved.or(rejected).or(unknown).first().waitFor();
  if (await rejected.isVisible()) return 'FAIL';
  if (await unknown.isVisible()) return 'BLOCKED';
  await page.getByRole('region', { name: '自动更新' }).getByText(track, { exact: true }).last().waitFor();
  await page.close();
  return 'PASS';
}

async function checkUpdates(root, page, report) {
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

async function roundTrip(first, reopen) {
  const initial = await first.field.getAttribute('title');
  if (!initial) return 'BLOCKED';
  const alternative = initial === 'stable' ? 'internal' : 'stable';
  let current = first;
  for (const track of [alternative, initial]) {
    const result = await change(current, track);
    if (result !== 'PASS') return result;
    current = await reopen();
    const value = await current.field.getAttribute('title');
    if (!value) return 'BLOCKED';
    if (value !== track) return 'FAIL';
  }
  return 'PASS';
}

export async function checkChannel(root, first, reopen) {
  const report = { action: 'BLOCKED', outcome: 'BLOCKED', recovery: 'BLOCKED', '57.6': 'BLOCKED' };
  const file = join(root, 'channels.json');
  await writeFile(file, JSON.stringify(report), { flag: 'wx' });
  try {
    await checkUpdates(root, first.page, report);
  } catch (error) {
    if (error.code === 'ERR_ASSERTION') {
      const key = ['action', 'outcome', 'recovery'].find(step => report[step] === 'BLOCKED');
      report[key] = 'FAIL';
    } else if (error.name !== 'TimeoutError') throw error;
  } finally {
    await writeFile(file, JSON.stringify(report));
  }
  try {
    report['57.6'] = await roundTrip(first, reopen);
  } catch (error) {
    if (error.name !== 'TimeoutError') throw error;
  } finally {
    await writeFile(file, JSON.stringify(report));
  }
}
