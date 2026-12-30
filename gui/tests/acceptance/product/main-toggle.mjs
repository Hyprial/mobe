import assert from 'node:assert/strict';
import { chatPage } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { button, input, token } from './support/chat.mjs';
import { fixture } from './support/fixture-3179.mjs';
import { preserved, question, running, state, stopped, toggle } from './support/agents.mjs';
import { receipt, run } from './support/runtime.mjs';

async function change({ page, calls }, control, agent, enable, workspace) {
  const method = enable ? 'agent.start' : 'agent.stop';
  const since = calls.length;
  const ready = () => toggle(page).isEnabled();
  await waitFor(ready, 'ready switch');
  assert.equal(await toggle(page).isChecked(), !enable);
  await toggle(page).click();
  if (enable) {
    const dialog = page.getByRole('dialog', { name: '允许 Pi 在此目录运行？', exact: true });
    await waitFor(async () => await dialog.isVisible() || calls.slice(since).some(c => c.method === method), 'start or consent');
    if (await dialog.isVisible()) {
      assert.ok((await dialog.innerText()).includes(workspace));
      await button(dialog, '允许并启动').click();
    }
  }
  const { params } = await receipt(calls, method, since);
  assert.equal(params.name, agent.agentId);
  const matches = row => row.main && row.agentId === agent.agentId && (enable ? running(row) : stopped(row));
  await waitFor(async () => matches(await state(control, agent.actor)), 'actual main process', 60_000);
  await waitFor(() => calls.slice(since).some(c => c.method === 'agent.list' &&
    c.answer?.ok && c.answer.result.agents.some(matches)), 'directory reflects process');
  await waitFor(async () => await ready() && await toggle(page).isChecked() === enable, 'switch settled');
  assert.equal(calls.slice(since).filter(c => c.method === method).length, 1);
  await button(page, '关闭面板').click();
}

await run({
  'F15.06': ({ step, probe }) => fixture('main-toggle', async ({ views: [view, other], info, control }) => {
    const { page, calls } = view;
    const agent = await state(control, info.main);
    assert.ok(agent.main && running(agent));
    const original = await step('action', async () => {
      const first = await question(view, agent);
      await button(chatPage(page), '打开对象面板').click();
      await change(view, control, agent, false);
      return first;
    });
    const since = calls.length;
    const draft = token();
    const prompt = chatPage(page).getByRole('button', { name: /^主 Agent (已停止|未运行)，打开对象面板$/ });
    await step('stopped', async () => {
      await prompt.waitFor();
      await input(page).fill(draft);
      await input(page).press('Enter');
      assert.equal(await input(page).inputValue(), draft);
      const send = button(chatPage(page), '发送');
      assert.ok(!await send.isVisible() || !await send.isEnabled());
    });
    await probe('independent', async () => {
      const second = await control('other-main');
      assert.ok(second.main && running(second) && second.agentId !== agent.agentId);
      await other.page.bringToFront();
      await question(other, second);
      await page.bringToFront();
      assert.ok(stopped(await state(control, agent.actor)));
      assert.ok(await prompt.isVisible());
    });
    await step('outcome', async () => {
      assert.equal(calls.slice(since).filter(c => c.method === 'message.send').length, 0);
      await prompt.click();
      await change(view, control, agent, true, info.workspace);
      await prompt.waitFor({ state: 'hidden' });
    });
    await step('draft', async () => {
      assert.equal(await input(page).inputValue(), draft);
      assert.equal(calls.slice(since).filter(c => c.method === 'message.send').length, 0);
    });
    const next = await step('resume', () => question(view, agent, draft, draft, false));
    await step('recovery', async () => {
      assert.equal(next.documentId, original.documentId);
      assert.equal(next.chat, original.chat);
      assert.notEqual(next.id, original.id);
      assert.equal(calls.slice(since).filter(c => c.method === 'message.send').length, 1);
      await preserved(page, original);
    });
  }),
});
