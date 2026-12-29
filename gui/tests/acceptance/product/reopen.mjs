import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { chatPage, recentConversation } from '../support/browser.mjs';
import { ipcCall } from '../support/daemon.mjs';
import { CONNECTED_READY, OWNER } from '../support/home.mjs';
import { checkDesktop } from './desktop.mjs';

const title = '重开后核对原群';

async function seed(socketPath) {
  const members = [];
  for (const name of ['alpha', 'beta']) {
    const created = await ipcCall(socketPath, 'agent.create', { name });
    assert.ok(created.ok && created.created);
    const { targets } = await ipcCall(socketPath, 'targets', { kind: 'agent' });
    const target = targets.find(row => row.displayName === name || row.targetUri?.endsWith(':' + name));
    assert.ok(target?.agentId);
    members.push(target.agentId);
  }
  const result = await ipcCall(socketPath, 'conversations.create', {
    from: 'user:' + OWNER, title, members, idempotencyKey: randomUUID(),
  });
  assert.ok(result.conversationId);
  await ipcCall(socketPath, 'conversations.post', {
    from: 'user:' + OWNER, conversationId: result.conversationId,
    message: '重开前记录', summary: '重开前记录', idempotencyKey: randomUUID(),
  });
  return result.conversationId;
}

async function openGroup(page, id) {
  await recentConversation(page, id).click();
  await chatPage(page).getByText('重开前记录', { exact: true }).first().waitFor();
}

async function account(page) {
  await page.getByRole('button', { name: '我的账号' }).click();
  const menu = page.getByRole('menu', { name: '账号' });
  await menu.waitFor();
  return menu;
}

await checkDesktop('F01.03', async (page, checks, id, open) => {
  await openGroup(page, id);
  const initial = await account(page);
  const name = await initial.locator('.app-account-menu__name').innerText();
  assert.ok(name.trim());
  await page.keyboard.press('Escape');
  await page.close();
  const next = await open();
  checks.action = 'PASS';
  checks.outcome = 'FAIL';
  await next.locator(CONNECTED_READY).waitFor();
  await openGroup(next, id);
  const menu = await account(next);
  if (await menu.locator('.app-account-menu__name').innerText() !== name) return;
  checks.outcome = 'PASS';
  checks.recovery = 'FAIL';
  await menu.getByText('退出本机登录', { exact: true }).click();
  await next.getByRole('button', { name: '退出登录', exact: true }).click();
  await next.getByRole('button', { name: '立即加入', exact: true }).waitFor();
  await next.close();
  const signedOut = await open();
  await signedOut.getByRole('button', { name: '立即加入', exact: true }).waitFor();
  await signedOut.getByText('请先登录', { exact: true }).waitFor();
  if (!await recentConversation(signedOut, id).isVisible()
    && !await signedOut.getByText('重开前记录', { exact: true }).first().isVisible()) checks.recovery = 'PASS';
}, seed);
