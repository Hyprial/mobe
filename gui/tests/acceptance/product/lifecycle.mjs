import assert from 'node:assert/strict';
import { openTargetChat } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { receipt, run } from './support/runtime.mjs';
import { fixture, connect } from './support/fixture-3179.mjs';
import { command, lostResponse, panel, preserved, question, running, state, stopped, toggle } from './support/agents.mjs';

async function change(view, control, enable, workspace) {
  const { page, calls } = view;
  const method = enable ? 'agent.start' : 'agent.stop';
  await panel(page, 'Code');
  assert.equal(await toggle(page).isChecked(), !enable);
  const since = calls.length;
  await command(page, enable ? '恢复' : '停用', toggle(page));
  if (enable) {
    const dialog = page.getByRole('dialog', { name: '允许 Pi 在此目录运行？', exact: true });
    await dialog.waitFor();
    assert.ok(workspace && (await dialog.innerText()).includes('在 ' + workspace + ' 中'));
    await dialog.getByRole('button', { name: '允许并启动', exact: true }).click();
  }
  const { params } = await receipt(calls, method, since);
  if (enable) assert.equal(params.cwd, workspace);
  assert.equal(params.name, (await state(control, 'Code')).agentId);
  await waitFor(async () => (enable ? running : stopped)(await state(control, 'Code')), method);
  await waitFor(async () => await toggle(page).isChecked() === enable, 'switch');
  assert.equal(calls.slice(since).filter(c => c.method === method).length, 1);
}

await run({
  'F17.06': ({ step, probe }) => fixture('lifecycle', async ({ views, control, browser, info }) => {
    let [view] = views;
    const code = await state(control, 'Code');
    const review = await state(control, 'Review');
    const history = await step('action', async () => {
      assert.ok(running(code) && running(review));
      const old = await question(view, code);
      const other = await question(view, review);
      assert.notEqual(old.chat, other.chat);
      await change(view, control, false);
      await openTargetChat(view.page, 'Code');
      await preserved(view.page, old);
      return old;
    });
    const independent = await probe('independent', () => question(view, review));
    await step('restart', async () => {
      await view.page.close();
      view = await connect(browser, await control('restart'));
      await waitFor(async () => running(await state(control, 'Review')), 'automatic restart', 60_000);
      assert.ok(stopped(await state(control, 'Code')));
      assert.equal((await state(control, 'Review')).agentId, review.agentId);
      await question(view, review);
      assert.ok(stopped(await state(control, 'Code')));
    });
    await step('history', async () => {
      await change(view, control, true, info.workspace);
      assert.equal((await state(control, 'Code')).agentId, code.agentId);
      const next = await question(view, code);
      assert.equal(next.chat, history.chat);
      await preserved(view.page, history);
    });
    await probe('outcome', async () => assert.ok(independent && running(await state(control, 'Code'))));
    await step('unknown', async () => {
      const { page } = view;
      await panel(page, 'Code');
      const pending = () => probe('pending', async () => {
        assert.ok(await toggle(page).isChecked());
        assert.equal(await page.getByText(/已停用|已停止/).count(), 0);
      });
      await lostResponse(view, 'agent.stop', () => command(page, '停用', toggle(page)),
        pending, row => row.agentId === code.agentId && stopped(row));
      await waitFor(async () => stopped(await state(control, 'Code')) && !await toggle(page).isChecked(), 'stop');
    });
    await step('recovery', async () => {
      await change(view, control, true, info.workspace);
      assert.equal((await question(view, code)).chat, history.chat);
    });
  }),
});
