import assert from 'node:assert/strict';
import { waitFor } from '../support/home.mjs';
import { bubble, button, group, input, submit, token } from './support/chat.mjs';
import { fixture } from './support/fixture-3178.mjs';
import { checkPosted, checkQuotePreview } from './support/conversation-checks.mjs';
import { ask, entries, turnsFor, verifyPlainText } from './support/replies.mjs';
import { run } from './support/runtime.mjs';

async function quote(page, id) {
  const row = page.locator('li[data-message-id=' + JSON.stringify(id) + ']');
  await row.hover();
  await row.getByRole('button', { name: /^回复：/ }).click();
  await button(page, '取消引用').waitFor();
}

await run({
  'F12.03': ({ step, probe, combine }) => fixture('questions', async ({ views: [owner, member], info, control }) => {
    const { page } = member;
    await group(owner, info);
    await group(member, info);
    const original = await step('action', () => ask(member, { ...info, sender: info.uidB },
      '按顺序编号：松果、铅笔', '1. 松果\n2. 铅笔', [], control));
    const send = async (text, mentions, quoted, name) => {
      const post = await submit(member, text, 'conversations.post', async () => {});
      const { result } = post;
      await bubble(owner.page, result.messageId).waitFor();
      const read = () => owner.calls.find(c => c.method === 'conversations.history' && c.answer?.ok &&
        c.answer.result.entries.some(e => e.messageId === result.messageId));
      await waitFor(read, 'other member sees the same reply');
      const { params, answer } = read();
      assert.equal(params.conversationId, info.group);
      assert.equal(answer.result.conversationId, info.group);
      const row = answer.result.entries.find(e => e.messageId === result.messageId);
      checkPosted(info, { text, mentions, quote: quoted }, post, row);
      const item = owner.page.locator('li[data-message-id=' + JSON.stringify(result.messageId) + ']');
      const previews = await item.locator('.chat-message__quote').evaluateAll(nodes => nodes.map(node => ({
        id: node.dataset.quoteId,
        name: node.querySelector('.chat-message__quote-author')?.textContent,
        excerpt: node.querySelector('.chat-message__quote-text')?.textContent,
      })));
      checkQuotePreview(previews, quoted, name);
      return result.messageId;
    };
    const box = input(page);
    await step('target', async () => {
      await quote(page, original);
      await box.press('End');
      await box.pressSequentially('倒序');
      const sent = await send('@Code 倒序', [info.agent], {
        messageId: original, from: info.agent, excerpt: '1. 松果\n2. 铅笔',
      }, 'Code');
      await waitFor(() => entries(member.calls, info.group).find(e =>
        e.from === info.agent && e.replyTo?.messageId === sent && e.message.trim() === '1. 铅笔\n2. 松果'),
      'only the quoted Agent answers this question', 60_000);
    });
    await step('outcome', async () => {
      assert.equal(await button(page, '取消引用').count(), 0);
      assert.equal(await box.inputValue(), '');
    });
    const plain = [];
    const cancel = button(page, '取消引用');
    await probe('cancel', async () => {
      const text = token();
      await box.fill(text);
      await quote(page, original);
      await cancel.click();
      assert.equal(await box.inputValue(), text);
      plain.push(await send(text, []));
    });
    await probe('replace', async () => {
      const text = token();
      const excerpt = token();
      const { params, result } = await submit(owner, excerpt, 'conversations.post');
      assert.equal(params.message, excerpt);
      assert.equal(params.conversationId, info.group);
      assert.equal(result.conversationId, info.group);
      assert.equal(result.actingPrincipal, 'user:' + info.uidA);
      await bubble(page, result.messageId).waitFor();
      await box.fill(text);
      await quote(page, original);
      await quote(page, result.messageId);
      assert.equal(await box.inputValue(), text);
      plain.push(await send(text, [], { messageId: result.messageId, from: 'user:' + info.uidA, excerpt }, '你'));
    });
    await probe('manual', async () => {
      await box.fill('');
      await box.pressSequentially('@');
      await page.getByRole('option', { name: '提及 Code，Agent', exact: true }).click();
      const text = token();
      await box.pressSequentially(text);
      const draft = await box.inputValue();
      await quote(page, original);
      await cancel.click();
      assert.equal(await box.inputValue(), draft);
      const sent = await send('@Code ' + text, [info.agent]);
      await waitFor(async () => (await turnsFor(control, info.group, sent)).some(t => t.id === sent),
        'explicit mention delivered', 60_000);
      for (const id of plain) {
        verifyPlainText(id, await turnsFor(control, info.group, id), entries(member.calls, info.group));
      }
    });
    combine('recovery', 'cancel', 'replace', 'manual');
  }),
});
