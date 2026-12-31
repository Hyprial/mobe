import assert from 'node:assert/strict';
import { waitFor } from '../support/home.mjs';
import { create, fixture, verifyChoice, writes } from './support/agent-coverage.mjs';
import { state } from './support/agents.mjs';
import { button } from './support/chat.mjs';
import { receipt, run } from './support/runtime.mjs';

const local = 'mobe-e2e-local/e2e-model';
const second = 'mobe-e2e-second/e2e-other';
const method = 'user.provider.models';

await run({
  'F16.09': ({ step, probe }) => fixture('models', async ({ control, views: [view] }) => {
    const { page, calls } = view;
    const form = await create(page, 'Choice');
    await page.getByRole('button', { name: /添加 harness/ }).click();
    const dialog = page.getByRole('dialog').last();
    await dialog.getByRole('combobox', { name: 'harness', exact: true }).click();
    await page.getByRole('option', { name: 'Pi', exact: true }).click();
    const option = id => dialog.getByRole('button').filter({ has: page.locator('small').filter({ hasText: id }) });
    const selected = id => button(dialog, '切换模型 ' + id);
    const retry = button(dialog, '重试');
    await probe('offline', async () => {
      const route = '**/daemon/request/' + method;
      let blocked = false;
      const fail = request => {
        blocked = true;
        return request.abort();
      };
      await page.route(route, fail);
      try {
        await button(dialog, '选择模型').click();
        const consent = button(page, '允许并读取模型');
        await waitFor(async () => blocked || await consent.isVisible(), 'model read');
        if (await consent.isVisible()) await consent.click();
        await dialog.getByRole('alert').filter({ hasText: /模型目录读取失败/ }).waitFor();
        assert.ok(blocked);
        assert.equal(writes(view, 'agent.create').length, 0);
      } finally {
        await page.unroute(route, fail);
      }
    });
    await step('action', async () => {
      if (await retry.isVisible()) await retry.click();
      await option(local).waitFor();
      await option(second).waitFor();
      const sources = dialog.getByRole('group', { name: '按来源筛选' });
      for (const [source, wanted, excluded] of [['mobe-e2e-second', second, local], ['mobe-e2e-local', local, second]]) {
        await sources.getByRole('button', { name: new RegExp(source) }).click();
        await option(wanted).waitFor();
        assert.equal(await option(excluded).count(), 0);
      }
      await option(local).click();
      await selected(local).waitFor();
    });
    await step('reselect', async () => {
      await control('disable');
      const providers = await control('access');
      assert.equal(providers.find(p => p.provider === 'mobe-e2e-local').enabled, false);
      await selected(local).click();
      await button(dialog, '刷新模型').click();
      await dialog.getByText(/当前选择已不在可用目录中/).waitFor();
      assert.equal(await option(local).count(), 0);
      await option(second).click();
      await selected(second).waitFor();
    });
    const since = calls.length;
    const id = await step('recovery', async () => {
      await button(dialog, '完成').click();
      const start = form.getByRole('switch', { name: '创建后立即启动' });
      if (await start.isChecked()) await start.click();
      await button(form, '创建').click();
      const { result } = await receipt(calls, 'agent.create', since);
      assert.ok(result.created && result.agent.agentId);
      return result.agent.agentId;
    });
    await step('outcome', async () => {
      const configured = await receipt(calls, 'agent.model.configure', since);
      const current = await state(control, 'Choice');
      assert.equal(current.agentId, id);
      const cell = await control('selected');
      verifyChoice(configured, await control('entry-binding'), cell, id, second);
      assert.equal(writes(view, 'agent.create').length, 1);
      assert.equal(writes(view, 'agent.start').length, 0);
    });
  }),
});
