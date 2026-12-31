/** A real group and draft, plus a second open view with an unsubmitted confirmation. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { nextResponse, sidebarPill } from '../../org/org-page.mjs';
import { button } from '../journey.mjs';
import { field, item, select } from '../publication.mjs';
import { canPreview, noPriorContent } from './checks.mjs';

export async function prepare({ ipc, page, username }) {
  const key = randomUUID().slice(0, 8);
  const name = '原组织-' + key;
  const title = '原群聊-' + key;
  const message = '已发送-' + key;
  const draft = '未发送-' + key;
  const from = 'user:' + username;
  const { org } = await ipc('org.create', { name, spaceId: randomUUID() });
  assert.ok(org);
  await ipc('org.use', { org });
  const { self } = await ipc('org.network', { org });
  assert.ok(self.owner === username && self.deviceId);
  const { agent } = await ipc('agent.create', { name: 'member-' + key });
  const { conversationId } = await ipc('conversations.create', {
    from, title, members: [agent.agentId], idempotencyKey: randomUUID(),
  });
  const { messageId } = await ipc('conversations.post', {
    from, conversationId, message, summary: message, idempotencyKey: randomUUID(),
  });
  assert.ok(conversationId && messageId);
  await page.reload({ waitUntil: 'domcontentloaded' });
  await sidebarPill(page).filter({ hasText: name }).waitFor();
  await select(page, conversationId);
  await item(page, messageId).filter({ hasText: message }).waitFor();
  await field(page).fill(draft);
  assert.equal(await field(page).inputValue(), draft);
  return {
    name, org, from, device: self.deviceId, conversationId, messageId, message, draft,
    markers: [name, title, username, message, draft, agent.agentId, 'member-' + key],
  };
}

export async function guard(page, org, proof) {
  const origin = new URL(page.url()).origin;
  let allowed = false;
  proof.noWrites = true;
  const protectedMethods = new Set([
    'org.delete', 'org.leave', 'org.remove', 'org.join', 'org.join.confirm', 'org.invite',
    'conversations.post', 'conversations.create', 'message.send', 'feed.blocks.publish',
  ]);
  await page.context().route(address => address.origin === origin && address.pathname.startsWith('/daemon/request/'),
    async route => {
      const request = route.request();
      const method = decodeURIComponent(new URL(request.url()).pathname.split('/').at(-1));
      if (!protectedMethods.has(method)) return route.fallback();
      if (method === 'org.delete' && allowed && canPreview(request.postDataJSON(), org)) {
        allowed = false;
        return route.fallback();
      }
      proof.noWrites = false;
      await route.abort();
    });
  return async (older, name) => {
    await sidebarPill(older).filter({ hasText: name }).click();
    const menu = older.getByRole('group', { name: '切换组织' });
    await button(menu.locator('[data-org="' + org + '"]'), '管理 ' + name).click();
    await older.getByRole('tab', { name: '基础信息', exact: true }).click();
    const danger = older.getByRole('region', { name: '危险操作' });
    allowed = true;
    try {
      const { body, status } = await nextResponse(older, 'org.delete', () => button(danger, '删除组织').click());
      assert.equal(status, 200);
      assert.ok(!allowed && body.ok && body.result.operationId && body.result.phase === 'pending-confirmation');
      const dialog = older.getByRole('dialog', { name: '删除组织 ' + name, exact: true });
      await dialog.getByLabel('输入组织名确认').fill(name);
      assert.ok(await button(dialog, '确认删除').isEnabled());
    } finally {
      allowed = false;
    }
  };
}

export async function clean(pages, markers) {
  for (const view of pages) {
    const text = await view.locator('body').innerText();
    const values = await view.locator('input:visible, textarea:visible').evaluateAll(nodes => nodes.map(n => n.value));
    const business = ['[data-page="chat"]:not(.first-use-page)', '[data-page="org"]:not(.first-use-page)',
      '[data-page="org-manage"]:not(.first-use-page)',
      '[data-org]', '[data-message-id]', '[data-conversation-id]'];
    const controls = await view.locator(business.map(selector => selector + ':visible').join(', ')).count()
      + await button(view, '确认删除').count() + await button(view, '当前组织，点击切换').count()
      + await field(view).count();
    if (!noPriorContent({ text, values, controls }, markers)) return false;
  }
  return true;
}

export async function recover({ page, ipc, username, proof }, pages, original) {
  const { org, name, device, from, conversationId, messageId, message, draft } = original;
  const { self } = await ipc('org.network', { org });
  proof.sameDevice = self.owner === username && self.deviceId === device;
  const { orgs } = await ipc('org.list');
  assert.ok(orgs.some(row => row.org === org));
  const back = button(page, '返回对话');
  await sidebarPill(page).or(back).first().waitFor({ timeout: 45_000 });
  if (await back.isVisible()) await back.click();
  await sidebarPill(page).waitFor({ timeout: 45_000 });
  await page.reload({ waitUntil: 'domcontentloaded' });
  await sidebarPill(page).waitFor({ timeout: 45_000 });
  if (!await sidebarPill(page).filter({ hasText: name }).isVisible()) {
    await sidebarPill(page).click();
    const row = page.getByRole('group', { name: '切换组织' }).locator('[data-org="' + org + '"]');
    await button(row, name).click();
  }
  await sidebarPill(page).filter({ hasText: name }).waitFor();
  await select(page, conversationId);
  await item(page, messageId).filter({ hasText: message }).waitFor();
  const { entries } = await ipc('conversations.history', { from, conversationId, mode: 'tail', limit: 50 });
  proof.history = entries.some(row => row.messageId === messageId && row.from === from && row.message === message)
    && !entries.some(row => row.message === draft);
  proof.retired = pages.length === 2 && (await Promise.all(
    pages.map(view => button(view, '确认删除').count()),
  )).every(count => count === 0);
}
