import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { launchOwnedBrowser } from '../org/staging-org-request.mjs';
import { clickAndRead } from './group-confirm-read.mjs';

let input = '';
for await (const chunk of process.stdin) input += chunk;
const { url, group, org, title, owner, member, joinedAtMs } = JSON.parse(input);
const address = new URL(url);
assert.ok(address.protocol === 'http:' && ['127.0.0.1', 'localhost', '[::1]'].includes(address.hostname));
assert.ok(address.port && !address.username && !address.password && address.hash.startsWith('#grant='));
assert.ok(owner !== member && Number.isSafeInteger(joinedAtMs));
const facts = { clicked: false, reread: false, closed: false, writes: 0 };
const button = (scope, name) => scope.getByRole('button', { name, exact: true });
const signal = name => join(process.env.TMPDIR, 'g23-' + name);

async function readCurrent(page) {
  const request = await page.waitForRequest(r =>
    new URL(r.url()).pathname === '/daemon/request/conversations.get' && r.postDataJSON().conversationId === group,
  );
  const response = await request.response();
  if (!response?.ok()) return false;
  const { result } = await response.json();
  return matchesCurrent(result, true);
}

function matchesCurrent(result, authorized) {
  return result.conversationId === group && result.canManageMembers === authorized
    && result.createdBy === 'user:' + owner && result.self === result.createdBy
    && result.members.length === 3
    && result.members.some(row => row.memberId === 'user:' + member && row.joinedAtMs === joinedAtMs);
}

async function openRemoval(page) {
  await page.route('**/*', route => {
    const target = new URL(route.request().url());
    if (target.origin !== address.origin && !['blob:', 'data:'].includes(target.protocol)) return route.abort();
    if (/\/(conversations\.members\.(?:remove|add)|org\.authority\.configure)$/.test(target.pathname)) {
      facts.writes += 1;
      return route.abort();
    }
    return route.continue();
  });
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 45_000 });
  await button(page.locator('.app-sidebar'), '当前组织，点击切换').click();
  const menu = page.getByRole('group', { name: '切换组织' });
  const selected = menu.locator(`[data-org="${org}"]`).getByRole('button').first();
  if (await selected.getAttribute('aria-current') === 'true') await page.keyboard.press('Escape');
  else await selected.click();
  await menu.waitFor({ state: 'hidden' });
  const entry = page.getByRole('navigation', { name: '最近对话' }).locator(`[data-conversation-id="${group}"]`);
  await entry.waitFor({ timeout: 60_000 });
  const panel = page.locator('aside.ui-object-panel');
  const [authorized] = await Promise.all([
    readCurrent(page),
    (async () => {
      await entry.getByRole('button').first().click();
      const open = button(page.locator('section[data-page="chat"]'), '打开对象面板').filter({ hasText: title });
      await open.waitFor();
      if (!await panel.count()) await open.click();
    })(),
  ]);
  assert.ok(authorized);
  await button(panel, '管理成员').click();
  await button(panel, '移除 ' + member).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByText('移出「' + title + '」？', { exact: true }).waitFor();
  const targets = dialog.getByRole('list', { name: '将移除的成员' });
  assert.equal(await targets.getByRole('listitem').count(), 1);
  await targets.getByText('@' + member, { exact: true }).waitFor();
  const confirm = button(dialog, '确认移除');
  assert.ok(await confirm.isVisible() && await confirm.isEnabled() && !facts.writes);
  await writeFile(signal('selected'), '', { flag: 'wx', mode: 0o600 });
  const timeout = AbortSignal.timeout(120_000);
  while (!existsSync(signal('confirm'))) {
    if (timeout.aborted || existsSync(signal('cancel'))) return;
    await delay(50);
  }
  if (!await confirm.isVisible() || !await confirm.isEnabled() || facts.writes) return;
  const { ok, result } = await clickAndRead(page, confirm, group, facts);
  facts.reread = ok === true && matchesCurrent(result, false);
  await dialog.waitFor({ state: 'hidden' });
  await panel.getByText('3 位成员', { exact: true }).waitFor();
  await panel.getByRole('list', { name: '群聊成员' }).getByText(member, { exact: true }).waitFor();
  facts.closed = !await panel.getByRole('button', { name: /管理成员|添加成员|移除/ }).count();
}

const { browser, server } = await launchOwnedBrowser();
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' });
  page.setDefaultTimeout(12_000);
  await openRemoval(page).catch(() => { facts.closed = false; });
} finally {
  try { await browser.close(); } finally { await server.close(); }
}
process.stdout.write(JSON.stringify(facts) + '\n');
