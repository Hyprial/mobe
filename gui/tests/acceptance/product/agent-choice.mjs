import assert from 'node:assert/strict';
import { openTargetChat } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { input, token } from './support/chat.mjs';
import { command, panel, preserved, question, state, stopped, toggle } from './support/agents.mjs';
import { fixture } from './support/fixture-3179.mjs';
import { run } from './support/runtime.mjs';

await run({
  'F10.03': ({ step }) => fixture('lifecycle', async ({ views: [view], control }) => {
    const { page, calls } = view;
    const agent = await state(control, 'Code');
    const other = await state(control, 'Review');
    const first = await step('action', () => question(view, agent));
    await step('target', async () => {
      assert.notEqual(agent.agentId, other.agentId);
      const second = await question(view, other);
      assert.notEqual(first.documentId, second.documentId);
      assert.notEqual(first.id, second.id);
    });
    const draft = token();
    await step('outcome', async () => {
      await openTargetChat(page, agent.actor);
      await preserved(page, first);
      await input(page).fill(draft);
      await panel(page, agent.actor);
      await command(page, '停用', toggle(page));
      await waitFor(async () => stopped(await state(control, agent.actor)), 'chosen Agent stopped');
    });
    await step('recovery', async () => {
      await openTargetChat(page, agent.actor);
      assert.equal(await input(page).inputValue(), draft);
      await input(page).press('Enter');
      await openTargetChat(page, other.actor);
      assert.equal(await input(page).inputValue(), '');
      await openTargetChat(page, agent.actor);
      assert.equal(await input(page).inputValue(), draft);
      assert.equal(calls.filter(c => c.method === 'message.send').length, 2);
    });
  }),
});
