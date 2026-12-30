import assert from 'node:assert/strict';
import { waitFor } from '../support/home.mjs';
import { bubble, button, group, input, submit, token } from './support/chat.mjs';
import { fixture } from './support/fixture-3178.mjs';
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
    const send = async (body, replyTo, mentions) => {
      const { params, result } = await submit(member, body, 'conversations.post', async () => {});
      assert.equal(params.conversationId, info.group);
      assert.equal(params.replyTo, replyTo);
      assert.deepEqual(params.mentions ?? [], mentions);
      assert.equal(result.actingPrincipal, 'user:' + info.uidB);
      await bubble(owner.page, result.messageId).waitFor();
      const read = () => entries(owner.calls, info.group).find(e => e.messageId === result.messageId);
      await waitFor(read, 'other member sees the same reply');
      assert.equal(read().replyTo?.messageId, replyTo);
      assert.equal(read().message, params.message);
      return result.messageId;
    };
    const box = input(page);
    await step('target', async () => {
      await quote(page, original);
      await box.press('End');
      await box.pressSequentially('倒序');
      const sent = await send('倒序', original, [info.agent]);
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
      plain.push(await send(text, undefined, []));
    });
    await probe('replace', async () => {
      const text = token();
      const { result } = await submit(owner, token(), 'conversations.post');
      await bubble(page, result.messageId).waitFor();
      await box.fill(text);
      await quote(page, original);
      await quote(page, result.messageId);
      assert.equal(await box.inputValue(), text);
      plain.push(await send(text, result.messageId, []));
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
      const sent = await send(text, undefined, [info.agent]);
      await waitFor(async () => (await turnsFor(control, info.group, sent)).some(t => t.id === sent),
        'explicit mention delivered', 60_000);
      for (const id of plain) {
        verifyPlainText(id, await turnsFor(control, info.group, id), entries(member.calls, info.group));
      }
    });
    combine('recovery', 'cancel', 'replace', 'manual');
  }),
});
