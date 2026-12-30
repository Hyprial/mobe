import assert from 'node:assert/strict';
import { waitFor } from '../support/home.mjs';
import { bubble, group, input, submit, token } from './support/chat.mjs';
import { fixtureFor, run } from './support/runtime.mjs';
import { entries } from './support/replies.mjs';
import { repliesFor, verifyRecipients } from './support/recipient-evidence.mjs';

const { fixture } = fixtureFor('3328', ['conversations.post', 'conversations.history']);

await run({
  'F12.10': ({ step }) => fixture('multi', async ({ info, views: [member], control }) => {
    await group(member, info);
    const { page, calls } = member;
    const { Code, Review } = info.workers;
    const post = async (names, reply) => {
      const text = token();
      const { params, result } = await submit(member, text, 'conversations.post', async box => {
        for (const name of names) {
          await box.pressSequentially('@');
          await page.getByRole('option', { name: '提及 ' + name + '，Agent', exact: true }).click();
        }
        await box.pressSequentially(text);
      });
      assert.equal(params.conversationId, info.group);
      assert.equal(result.actingPrincipal, 'user:' + info.uidB);
      assert.deepEqual([...(params.mentions ?? [])].sort(), reply ? [Code] : names.map(name => info.workers[name]).sort());
      if (reply) assert.equal(params.replyTo?.messageId ?? params.replyTo, reply);
      return { id: result.messageId, text };
    };
    const answers = async ({ id, text }, expected) => {
      const read = () => repliesFor(entries(calls, info.group), id);
      await waitFor(() => read().length >= expected.length, 'linked answers', 60_000);
      const rows = read();
      const counts = await control('turns:' + JSON.stringify(id));
      verifyRecipients(rows, expected, text, counts);
      for (const row of rows) {
        const answer = bubble(page, row.messageId);
        await answer.waitFor();
        assert.equal((await answer.innerText()).trim(), text);
      }
      return rows.find(row => row.from === Code).messageId;
    };
    const task = await step('action', () => post(['Code', 'Review']));
    const first = await step('outcome', () => answers(task, [Code, Review]));
    const follow = await step('single-reply', async () => {
      await page.locator('li[data-message-id=' + JSON.stringify(first) + '] .chat-message__reply').click();
      const question = await post([], first);
      await answers(question, [Code]);
      return question;
    });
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
      await answers(follow, [Code]);
    });
  }),
});
