import assert from 'node:assert/strict';
import { recentConversation } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { bubble, input, token } from './support/chat.mjs';
import { fixture } from './support/fixture-3178.mjs';
import { run } from './support/runtime.mjs';
import { topics } from './topic-tools.mjs';

await run({
  G14: ({ step }) => fixture('questions', async data => {
    const { member, owner, choose, post } = await step('action', () => topics(data));
    const drafts = [token(), token()];
    await step('drafts', async () => {
      for (const second of [false, true]) {
        await choose(member, second);
        assert.equal(await input(member.page).inputValue(), '');
        await input(member.page).fill(drafts[Number(second)]);
      }
    });
    const sent = [];
    await step('outcome', async () => {
      for (const second of [false, true]) {
        await choose(member, second);
        const text = drafts[Number(second)];
        assert.equal(await input(member.page).inputValue(), text);
        sent.push(await post(member, second, text));
      }
      assert.notEqual(sent[0], sent[1]);
    });
    await step('recovery', async () => {
      for (const second of [true, false]) {
        await choose(owner, second);
        await bubble(owner.page, sent[Number(second)]).waitFor();
        assert.equal(await bubble(owner.page, sent[Number(!second)]).count(), 0);
      }
    });
  }),
  'F14.02': ({ step }) => fixture('questions', async data => {
    const { owner, member, choose, post } = await step('action', () => topics(data));
    const draft = token();
    const { page } = member;
    await choose(member, false);
    await input(page).fill(draft);
    await choose(member, true);
    const unread = recentConversation(page, data.info.group).first().locator('.ui-list-row__badge > [aria-hidden="true"]');
    const late = await step('late', async () => {
      await choose(owner, false);
      const id = await post(owner, false, token());
      await waitFor(async () => await unread.isVisible() && (await unread.innerText()).trim() === '1', 'unread on original topic');
      assert.equal(await bubble(page, id).count(), 0);
      return id;
    });
    await step('outcome', async () => {
      await choose(member, false);
      await bubble(page, late).waitFor();
      await unread.waitFor({ state: 'hidden' });
      assert.equal(await input(page).inputValue(), draft);
    });
    await step('recovery', async () => {
      await choose(member, true);
      assert.equal(await input(page).inputValue(), '');
      assert.equal(await bubble(page, late).count(), 0);
      await choose(member, false);
      assert.equal(await input(page).inputValue(), draft);
    });
  }),
});
