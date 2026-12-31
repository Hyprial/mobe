import assert from 'node:assert/strict';
import { openContacts, openTargetChat } from '../support/browser.mjs';
import { preserved, question, running, state } from './support/agents.mjs';
import { fixture } from './support/fixture-3179.mjs';
import { run } from './support/runtime.mjs';

await run({
  'F15.02': ({ step }) => fixture('main', async ({ views: [view], info, control }) => {
    const agent = await state(control, info.main);
    assert.ok(agent.main && running(agent));
    const first = await step('action', () => question(view, agent, '按顺序编号：买菜、还书', '1. 买菜\n2. 还书'));
    const second = await step('reverse', () => question(view, agent, '倒序', '1. 还书\n2. 买菜', false));
    await step('outcome', async () => {
      assert.equal(first.documentId, second.documentId);
      assert.equal(first.chat, second.chat);
      assert.equal(new Set([first.id, first.sent, second.id, second.sent]).size, 4);
      assert.equal(view.calls.filter(c => c.method === 'message.send').length, 2);
    });
    await step('recovery', async () => {
      await openContacts(view.page);
      await openTargetChat(view.page, agent.actor);
      await preserved(view.page, first);
      await preserved(view.page, second);
      assert.ok(running(await state(control, info.main)));
      assert.equal(view.calls.filter(c => c.method === 'message.send').length, 2);
    });
  }),
});
