import assert from 'node:assert/strict';
import { chatPage } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { create, field, fixture, tab, verifyRetry, writes } from './support/agent-coverage.mjs';
import { addHarness, question, reconciled, running, state, verifyStart } from './support/agents.mjs';
import { button } from './support/chat.mjs';
import { receipt, run } from './support/runtime.mjs';

async function approve(page, folder) {
  const dialog = page.getByRole('dialog', { name: '允许 Pi 在此目录运行？', exact: true });
  await dialog.waitFor({ timeout: 30_000 });
  assert.ok((await dialog.innerText()).includes(folder));
  await button(dialog, '允许并启动').click();
}

async function prepare(page, name) {
  const form = await create(page, name);
  await addHarness(page);
  assert.ok(await form.getByRole('switch', { name: '创建后立即启动' }).isChecked());
  return form;
}

await run({
  'F17.02': async ({ step, probe }) => {
    await probe('unknown', () => fixture('create', async ({ info, views: [view], control }) => {
      const { page, calls } = view;
      const form = await prepare(page, 'Uncertain');
      await field(form, '工作目录').fill(info.folder);
      await button(form, '创建').click();
      const { result } = await receipt(calls, 'agent.create');
      const id = result.agent.agentId;
      assert.ok(result.created && id);
      let failedAt;
      const route = '**/daemon/request/agent.start';
      const lost = async request => {
        await request.fetch({ maxRetries: 0 });
        failedAt = calls.length;
        await request.abort();
      };
      await page.route(route, lost, { times: 1 });
      try {
        await approve(page, info.folder);
        await page.getByText(/启动结果未知，请核对运行状态/).first().waitFor();
        assert.equal(await page.getByText(/启动成功|已成功启动/).count(), 0);
        await waitFor(() => reconciled(calls, failedAt, row => row.agentId === id && running(row)),
          'fresh running state of original Agent', 60_000);
        assert.equal((await state(control, 'Uncertain')).agentId, id);
        assert.deepEqual(writes(view, 'agent.start').map(c => c.params.name), [id]);
        assert.equal(writes(view, 'agent.create').length, 1);
      } finally {
        await page.unroute(route, lost);
      }
    }));
    await fixture('create', async ({ info, views: [view], control }) => {
      const { page, calls } = view;
      const form = await prepare(page, 'Auto');
      const cwd = field(form, '工作目录');
      await probe('invalid-directory', async () => {
        await cwd.fill(info.restricted);
        await button(form, '创建').click();
        await cwd.locator('..').getByRole('alert').filter({ hasText: /目录|路径|权限/ }).waitFor();
        assert.equal(await cwd.inputValue(), info.restricted);
        await tab(form, '身份');
        assert.equal(await field(form, '名字').inputValue(), 'Auto');
        assert.equal(await field(form, '职责').inputValue(), '核对资料');
        assert.ok(!(await control('state')).some(row => row.actor === 'Auto'));
        assert.equal(writes(view, 'agent.start').length, 0);
      });
      const since = calls.length;
      const id = await step('action', async () => {
        await tab(form, '运行');
        await cwd.fill(info.folder);
        await button(form, '创建').click();
        const { result } = await receipt(calls, 'agent.create', since);
        assert.equal(result.created, true);
        assert.equal(result.agent.actor, 'Auto');
        await approve(page, info.folder);
        return result.agent.agentId;
      });
      await step('outcome', async () => {
        const { params, result } = await receipt(calls, 'agent.start', since);
        verifyStart(params, result, id, info.folder);
        const row = await state(control, 'Auto');
        assert.equal(row.agentId, id);
        assert.ok(running(row));
        await question(view, row);
        assert.equal(writes(view, 'agent.create', since).length, 1);
        assert.equal(writes(view, 'agent.start', since).length, 1);
      });
    });
    await fixture('create', async ({ info, views: [view], control }) => {
      const { page, calls } = view;
      const form = await prepare(page, 'Retry');
      await field(form, '工作目录').fill(info.folder);
      await button(form, '创建').click();
      const { result } = await receipt(calls, 'agent.create');
      const id = result.agent.agentId;
      await step('recovery', async () => {
        try {
          assert.equal(await control('disconnect-folder'), false);
          await approve(page, info.folder);
          const failed = () => writes(view, 'agent.start')[0]?.answer;
          await waitFor(failed, 'startup failure');
          assert.equal(failed().code, 'HARNESS_CWD_MISSING');
          assert.equal((await state(control, 'Retry')).agentId, id);
          const notice = page.getByRole('alert').or(page.getByRole('status')).filter({ hasText: '已创建 Retry' });
          await notice.waitFor();
          const message = await notice.innerText();
          assert.match(message, /启动.*(未完成|失败)|未启动/);
          assert.match(message, /目录/);
          assert.ok(!message.includes(failed().code));
          if (!await chatPage(page).getByRole('heading', { name: 'Retry' }).isVisible()) {
            await button(page, '开始对话').click();
          }
          await button(chatPage(page), '查看详情').click();
          await button(page, '修改工作目录').waitFor();
          await probe('diagnostics', async () => {
            const expand = page.getByText(/诊断信息/).first();
            await expand.click();
            await page.getByText(failed().code, { exact: false }).first().waitFor();
            await expand.click();
          });
          await button(page, '修改工作目录').click();
          await field(page, '工作目录').fill(info.repaired);
          await button(page, '保存').click();
          await waitFor(async () => (await state(control, 'Retry')).cwd === info.repaired, 'directory saved');
          const since = calls.length;
          await button(page, '重新启动').click();
          await waitFor(async () => writes(view, 'agent.start', since).length ||
            await button(page, '允许并启动').isVisible(), 'retry or consent');
          if (await button(page, '允许并启动').isVisible()) await approve(page, info.repaired);
          const retry = await receipt(calls, 'agent.start', since);
          verifyStart(retry.params, retry.result, id, info.repaired);
          await question(view, await state(control, 'Retry'));
        } finally {
          assert.equal(await control('restore-folder'), true);
        }
      });
      await step('unique', async () => {
        verifyRetry(calls, id);
        assert.equal((await state(control, 'Retry')).agentId, id);
      });
    });
  },
});
