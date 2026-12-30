import assert from 'node:assert/strict';
import { recentConversation } from '../support/browser.mjs';
import { bubble, button, group, ids, submit, token } from './support/chat.mjs';
import { fixture } from './support/fixture-3178.mjs';
import { entries } from './support/replies.mjs';
import { assertCurrentMembership, currentPreview, evidence, historyReady, verifiedEmptySearch } from './support/recipient-evidence.mjs';
import { run, Unavailable } from './support/runtime.mjs';

async function search(page, keyword, conversation, expected) {
  await button(page, '搜索').click();
  const box = page.getByRole('searchbox', { name: '搜索对话' });
  try {
    await box.fill(keyword);
    const result = page.locator('[data-search-conversation-id=' + JSON.stringify(conversation) + ']');
    if (expected) {
      await result.filter({ hasText: keyword }).waitFor();
    } else {
      const state = page.locator('[data-chat-search]');
      await state.getByText('没有匹配的对话', { exact: true }).waitFor();
      if (await state.getAttribute('data-chat-search') === 'unavailable') throw new Unavailable();
      assert.ok(verifiedEmptySearch(await state.getAttribute('data-chat-search'), await box.inputValue(), keyword));
      assert.equal(await result.count(), 0);
      assert.equal(await page.locator('[data-search-conversation-id]').filter({ hasText: keyword }).count(), 0);
    }
  } finally {
    await box.press('Escape');
  }
}

await run({
  'F13.03': ({ step, probe }) => fixture('membership', async ({ info, views: [owner, member], control }) => {
    const { page, calls } = member;
    const recent = recentConversation(page, info.group).first();
    const key = token();
    const fresh = token();
    const post = async text => (await submit(owner, text, 'conversations.post')).result.messageId;
    const join = async () => {
      await control('add');
      await recent.waitFor({ timeout: 45_000 });
      await group(member, info);
    };
    await group(owner, info);
    const before = await post(token());
    const old = await step('action', async () => {
      await join();
      const id = await post(key);
      await bubble(page, id).waitFor({ timeout: 45_000 });
      await recent.filter({ hasText: key }).waitFor();
      await search(page, key, info.group, true);
      return id;
    });
    const save = page.locator('li[data-message-id=' + JSON.stringify(old) + ']')
      .getByRole('button', { name: '保存消息', exact: true });
    const saved = await save.isVisible();
    await step('outcome', async () => {
      if (saved) {
        await save.click();
        await page.locator('li[data-message-id=' + JSON.stringify(old) + ']')
          .getByRole('button', { name: '取消保存', exact: true }).waitFor();
      }
      await control('remove');
      await recent.waitFor({ state: 'detached', timeout: 45_000 });
      await bubble(page, old).waitFor({ state: 'detached' });
      await search(page, key, info.group, false);
    });
    let outside;
    let since;
    await step('preview', async () => {
      outside = await post(token());
      since = calls.length;
      await join();
      const subtitle = recent.locator('.ui-list-row__subtitle');
      let preview;
      await evidence(async () => {
        assert.ok(!(await recent.innerText()).includes(key));
        preview = currentPreview(calls.slice(since), info.group);
        return preview !== undefined;
      }, 'rejoined preview');
      await subtitle.waitFor();
      assert.ok(!preview || ![before, old, outside].includes(preview.messageId));
      assert.ok(!preview?.excerpt.includes(key));
      const expected = preview?.excerpt.trim() ||
        (preview?.bodyOmitted ? '这条消息没有保存正文。' : '还没有消息');
      await subtitle.filter({ hasText: expected }).waitFor();
      assert.ok(!(await recent.innerText()).includes(key));
      await search(page, key, info.group, false);
    });
    let current;
    await probe('recovery', async () => {
      current = await post(fresh);
      await bubble(page, current).waitFor({ timeout: 45_000 });
      await recent.filter({ hasText: fresh }).waitFor();
      await search(page, fresh, info.group, true);
      await search(page, key, info.group, false);
      assert.ok(!(await recent.innerText()).includes(key));
    });
    await probe('history', async () => {
      if (!current) throw new Unavailable();
      const read = () => entries(calls.slice(since), info.group).map(row => row.messageId);
      await evidence(() => {
        for (const id of [before, old, outside]) assert.ok(!read().includes(id));
        return historyReady(calls.slice(since), info.group, current);
      }, 'new membership history');
      assertCurrentMembership(await ids(page), read(), [before, old, outside], current);
    });
    await step('saved', async () => {
      const open = button(page, '已保存');
      if (!saved || !await open.isVisible()) throw new Unavailable();
      await open.click();
      const list = page.getByRole('list', { name: '已保存' });
      await list.waitFor();
      assert.ok(!(await list.innerText()).includes(key));
    });
  }),
});
