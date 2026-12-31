import assert from 'node:assert/strict';
import { openContacts } from '../support/browser.mjs';
import { desktop, from } from './journey.mjs';
import { bubble, button, token } from './support/chat.mjs';
import { run, Unavailable } from './support/runtime.mjs';

const title = '同名项目组';
async function seed(ipc) {
  const groups = new Map();
  for (const name of ['North', 'South']) {
    const { agent } = await ipc('agent.create', { name });
    const { conversationId } = await ipc('conversations.create', {
      from, title, members: [agent.agentId], idempotencyKey: 'search-group-' + name,
    });
    const message = token();
    const { messageId } = await ipc('conversations.post', {
      from, conversationId, message, summary: message, idempotencyKey: 'search-anchor-' + name,
    });
    groups.set(conversationId, { messageId, message });
  }
  assert.equal(groups.size, 2);
  return groups;
}

await run({
  'F13.01': async ({ step }) => {
    if (!process.env.MOBE_BIN || process.env.MOBE_NETWORK_ISOLATED !== '1') throw new Unavailable();
    await desktop({ seed }, async ({ page, fixture: groups }) => {
      const matches = page.locator('[data-search-conversation-id]');
      const search = page.getByRole('searchbox', { name: '搜索对话' });
      const query = async () => {
        await search.fill(title);
        await matches.nth(1).waitFor();
        assert.equal(await matches.count(), 2);
      };
      await step('action', async () => {
        await openContacts(page);
        await button(page, '搜索').click();
        await query();
      });
      await step('empty', async () => {
        await search.fill('找不到的会话' + token());
        await page.getByText('没有匹配的对话').waitFor();
        assert.equal(await matches.count(), 0);
        await search.clear();
        await query();
      });
      const target = await step('outcome', async () => {
        const row = matches.nth(1);
        const id = await row.getAttribute('data-search-conversation-id');
        const selected = groups.get(id);
        assert.ok(selected);
        assert.ok((await row.innerText()).includes(selected.message));
        await row.getByRole('button').click();
        await bubble(page, selected.messageId).waitFor();
        for (const [other, record] of groups) {
          if (id !== other) assert.equal(await bubble(page, record.messageId).count(), 0);
        }
        return id;
      });
      await step('recovery', async () => {
        const path = '**/daemon/request/conversations.list';
        await page.route(path, route => route.abort('internetdisconnected'));
        const retry = page.locator('.chat-search__body').getByRole('button', { name: /重试|重新读取/ });
        try {
          await page.reload({ waitUntil: 'domcontentloaded' });
          await button(page, '搜索').click();
          await retry.waitFor();
        } finally {
          await page.unroute(path);
        }
        await retry.click();
        await query();
        await page.locator('[data-search-conversation-id="' + target + '"] button').click();
        await bubble(page, groups.get(target).messageId).waitFor();
      });
    });
  },
});
