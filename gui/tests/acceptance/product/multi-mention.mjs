import assert from 'node:assert/strict';
import { waitFor } from '../support/home.mjs';
import { bubble, group, ids, input, messages, submit, token } from './support/chat.mjs';
import { fixtureFor, run } from './support/runtime.mjs';
import { entries } from './support/replies.mjs';
import { checkPosted } from './support/conversation-checks.mjs';
import { acceptedPost, firstReply, repliesFor, verifyRecipients } from './support/recipient-evidence.mjs';

const { fixture } = fixtureFor('3328', ['conversations.post', 'conversations.history']);

await run({
  'F12.10': ({ step }) => fixture('multi', async ({ info, views: [member], control }) => {
    await group(member, info);
    const { page, calls } = member;
    const { Code, Review } = info.workers;
    const post = async (names, reply) => {
      const text = token();
      const start = calls.length;
      const { params, result } = await submit(member, text, 'conversations.post', async box => {
        for (const name of names) {
          await box.pressSequentially('@');
          await page.getByRole('option', { name: '提及 ' + name + '，Agent', exact: true }).click();
        }
        await box.press('End');
        await box.pressSequentially(text);
      });
      assert.equal(params.conversationId, info.group);
      assert.equal(result.actingPrincipal, 'user:' + info.uidB);
      acceptedPost(result, info.group);
      const mentions = reply ? [reply.from] : names.map(name => info.workers[name]);
      assert.deepEqual([...(params.mentions ?? [])].sort(), [...mentions].sort());
      const verify = async since => {
        if (!reply) return;
        const name = Object.keys(info.workers).find(key => info.workers[key] === reply.from);
        const read = () => entries(calls.slice(since), info.group).find(row => row.messageId === result.messageId);
        await waitFor(read, 'posted follow-up in history');
        const quote = { messageId: reply.messageId, from: reply.from, excerpt: reply.message };
        checkPosted(info, { text: '@' + name + ' ' + text, mentions, quote }, { params, result }, read());
      };
      await verify(start);
      return { id: result.messageId, text, verify };
    };
    const answers = async ({ id, text }, expected) => {
      const read = () => repliesFor(entries(calls, info.group), id);
      await waitFor(() => read().length >= expected.length, 'linked answers', 60_000);
      const rows = read();
      const counts = await control('turns:' + JSON.stringify(id));
      verifyRecipients(rows, expected, text, counts, info.workers);
      for (const row of rows) {
        const answer = bubble(page, row.messageId);
        await answer.waitFor();
        assert.equal((await answer.innerText()).trim(), text);
      }
      return firstReply(rows, await ids(page));
    };
    const task = await step('action', () => post(['Code', 'Review']));
    const first = await step('outcome', () => answers(task, [Code, Review]));
    const follow = await step('single-reply', async () => {
      const row = messages(page).and(page.locator('[data-message-id=' + JSON.stringify(first.messageId) + ']'));
      await row.hover();
      await row.getByRole('button', { name: /^回复：/ }).click();
      await page.getByRole('button', { name: '取消引用', exact: true }).waitFor();
      const question = await post([], first);
      await answers(question, [first.from]);
      return question;
    });
    const reload = calls.length;
    await step('unavailable', async () => {
      await control('remove-review');
      await page.reload({ waitUntil: 'domcontentloaded' });
      await group(member, info);
      await input(page).pressSequentially('@');
      await page.getByRole('option', { name: '提及 Code，Agent' }).waitFor();
      assert.equal(await page.getByRole('option', { name: '提及 Review，Agent' }).count(), 0);
      await input(page).fill('');
    });
    await step('recovery', async () => {
      await answers(await post(['Code']), [Code]);
      await answers(task, [Code, Review]);
      await follow.verify(reload);
      await answers(follow, [first.from]);
    });
  }),
});
