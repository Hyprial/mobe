import assert from 'node:assert/strict';
import { chatPage, recentConversation } from '../support/browser.mjs';
import { bubble, button, group, input, submit, token } from './support/chat.mjs';
import { fixture } from './support/fixture-3178.mjs';
import { entries } from './support/replies.mjs';
import { run } from './support/runtime.mjs';

function journey(exercise) {
  return ({ step }) => fixture('questions', async ({ info, views: [owner, member], control }) => {
    await group(owner, info);
    await group(member, info);
    const { page, calls } = member;
    const key = token();
    const text = key + '  🙂\nhttps://example.test/message';
    const send = async body => {
      const { result } = await submit(owner, body, 'conversations.post');
      await bubble(page, result.messageId).waitFor({ timeout: 45_000 });
      return result.messageId;
    };
    const earlier = await send('上文 ' + key);
    const id = await send(text);
    const since = calls.length;
    const row = message => chatPage(page).locator('li[data-message-id=' + JSON.stringify(message) + ']');
    const open = () => button(row(id), '消息操作').click();
    const revoke = async () => {
      await control('remove');
      await recentConversation(page, info.group).first().waitFor({ state: 'detached', timeout: 45_000 });
    };
    await exercise({ page, step, text, key, row, id, earlier, open, revoke, info, calls });
    await step('no-send', () => {
      assert.equal(calls.slice(since).filter(c => ['conversations.post', 'message.send'].includes(c.method)).length, 0);
    });
  });
}

await run({
  'F12.09': journey(async ({ step, page, open, text }) => {
    const origin = new URL(page.url()).origin;
    const draft = input(page);
    const paste = async () => {
      await draft.fill('');
      await draft.press('ControlOrMeta+v');
      assert.equal(await draft.inputValue(), text);
    };
    await step('action', async () => {
      await page.context().grantPermissions(['clipboard-read', 'clipboard-write'], { origin });
      await draft.fill('保留草稿');
      await open();
      await button(page, '复制正文').click();
    });
    await step('outcome', async () => {
      await page.getByText('已复制', { exact: true }).waitFor();
      await button(page, '关闭对话框').click();
      assert.equal(await draft.inputValue(), '保留草稿');
      await paste();
    });
    await step('recovery', async () => {
      await draft.fill('替换剪贴板中的上次结果');
      await draft.selectText();
      await draft.press('ControlOrMeta+c');
      await page.context().clearPermissions();
      await page.context().grantPermissions([], { origin });
      await open();
      await button(page, '复制正文').click();
      const field = page.getByLabel('手动复制正文');
      await field.waitFor();
      assert.equal(await field.evaluate(el => el.readOnly && el.value.slice(el.selectionStart, el.selectionEnd)), text);
      await field.press('ControlOrMeta+c');
      await button(page, '关闭对话框').click();
      await page.context().grantPermissions(['clipboard-read', 'clipboard-write'], { origin });
      await paste();
    });
  }),
  'F13.02': journey(async ({ step, page, key, row, id, earlier, revoke }) => {
    const search = page.getByLabel('查找消息', { exact: true });
    const hit = async target => {
      await row(target).and(page.locator('.chat-message--highlight')).waitFor();
      assert.ok(await row(target).evaluate(el => {
        const viewport = el.closest('.chat-stream').getBoundingClientRect();
        const box = el.getBoundingClientRect();
        return box.bottom > viewport.top && box.top < viewport.bottom;
      }));
    };
    await step('action', async () => {
      await button(page, '搜索本对话').click();
      await search.fill(key);
    });
    await step('outcome', async () => {
      await hit(id);
      await button(page, '上一条匹配').click();
      await hit(earlier);
      await button(page, '下一条匹配').click();
      await hit(id);
    });
    await step('recovery', async () => {
      await search.fill(token());
      await page.getByText('已加载消息中无匹配').waitFor();
      await search.fill(key);
      await hit(id);
      await revoke();
      await search.waitFor({ state: 'detached' });
    });
  }),
  'F28.05': journey(async ({ step, page, calls, info, id, open, revoke }) => {
    const panel = page.getByRole('dialog', { name: '消息详情' });
    await step('action', open);
    await step('outcome', async () => {
      const source = entries(calls, info.group).find(row => row.messageId === id);
      assert.equal(source.from, 'user:' + info.uidA);
      const [author, , topic] = await panel.locator('dd').allTextContents();
      assert.ok(author && author !== '我');
      assert.equal(await panel.locator('time').getAttribute('datetime'), new Date(source.createdAtMs).toISOString());
      assert.ok(topic.includes('每周同步'));
    });
    await step('recovery', async () => {
      await button(panel, '关闭对话框').click();
      await open();
      await revoke();
      await panel.waitFor({ state: 'detached' });
    });
  }),
});
