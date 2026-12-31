import assert from 'node:assert/strict';
import { openContacts } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { bubble, button, group, ids, submit, token } from './support/chat.mjs';
import { fixture } from './support/fixture-3178.mjs';
import { run } from './support/runtime.mjs';

await run({
  'F28.01': ({ step }) => fixture('questions', async ({ views: [owner, member], info }) => {
    const { page } = member;
    const sent = [];
    await step('action', async () => {
      await group(owner, info);
      await openContacts(page);
      for (let index = 0; index < 41; index++) {
        const { result } = await submit(owner, token(), 'conversations.post');
        sent.push(result.messageId);
      }
      assert.equal(new Set(sent).size, 41);
      await group(member, info);
      await bubble(page, sent.at(-1)).waitFor();
    });
    const visible = async () => (await ids(page)).filter(id => sent.includes(id));
    const more = button(page, '加载更多消息');
    const initial = await step('paging', async () => {
      await more.waitFor();
      const shown = await visible();
      assert.ok(shown.length > 0 && shown.length < sent.length);
      return shown;
    });
    await step('recovery', async () => {
      const path = '**/daemon/request/conversations.history';
      const interrupt = route => route.request().postDataJSON().mode === 'older' ? route.abort() : route.continue();
      await page.route(path, interrupt);
      const failure = page.waitForEvent('requestfailed', r => r.url().endsWith('conversations.history') && r.postDataJSON().mode === 'older');
      await more.click();
      await failure;
      await page.unroute(path, interrupt);
      assert.deepEqual(await visible(), initial);
    });
    await step('outcome', async () => {
      let current = initial;
      while (current.length < sent.length) {
        await more.click();
        await waitFor(async () => (await visible()).length > current.length, 'older messages');
        const expanded = await visible();
        assert.ok(expanded.length - current.length <= 30);
        assert.deepEqual(expanded.slice(-current.length), current);
        current = expanded;
      }
      assert.deepEqual(current, sent);
    });
  }),
});
