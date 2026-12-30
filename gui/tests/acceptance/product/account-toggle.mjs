import assert from 'node:assert/strict';
import { openTargetChat } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { available, fixture, writes } from './support/agent-coverage.mjs';
import { question, state, verifyBinding } from './support/agents.mjs';
import { button, submit, token } from './support/chat.mjs';
import { receipt, run, Unavailable } from './support/runtime.mjs';

const provider = 'mobe-e2e-local';
const read = async control => (await control('access')).find(row => row.provider === provider);
const keys = page => page.getByRole('switch', { name: /切换 mobe-e2e-local Key/ });
const toggle = page => page.getByRole('switch', { name: '切换 ' + provider + ' 启用状态', exact: true });

async function directory(page) {
  await page.locator('.app-sidebar').getByRole('button', { name: /^设备(?:：|$)/ }).click();
  const here = page.getByRole('list', { name: '设备列表' }).getByRole('listitem')
    .filter({ has: page.getByText('当前', { exact: true }) });
  await here.getByRole('button', { name: / 的设置$/ }).click();
  await page.getByText('本机模型账号', { exact: true }).first().click();
  const consent = page.getByRole('button', { name: /^允许并(读取服务商|查看账号列表)$/ });
  const head = page.locator('.model-provider__head').filter({ hasText: provider });
  await waitFor(async () => await consent.isVisible() || await head.isVisible(), 'provider directory');
  if (await consent.isVisible()) await consent.click();
  await head.click();
  await keys(page).first().waitFor();
}

async function change(view, control, item, scope, enabled) {
  const since = view.calls.length;
  assert.equal(await item.isChecked(), !enabled);
  await item.click();
  const { params } = await receipt(view.calls, 'user.provider.setEnabled', since);
  assert.equal(params.provider, provider);
  assert.equal(params.scope, scope);
  assert.equal(params.enabled, enabled);
  const current = await read(control);
  const target = scope === 'key' ? current.keys.find(k => k.keyId === params.keyId) : current;
  assert.equal(target.enabled, enabled);
  return params.keyId;
}

await run({
  'F16.05': ({ step, probe }) => fixture('accounts', async ({ views: [view], control }) => {
    const { page } = view;
    const agent = await state(control, 'Code');
    const binding = await control('binding');
    assert.equal(binding.binding.configuration.model, provider + '/e2e-model');
    await question(view, agent);
    await directory(page);
    const original = await read(control);
    assert.equal(original.keys.length, 2);
    assert.ok(original.keys.every(k => k.enabled));
    await probe('dependencies', async () => {
      const list = await available(button(page, '使用此账号的 Agent').first());
      await list.click();
      await page.getByText('Code', { exact: true }).first().waitFor();
      await page.reload();
      await directory(page);
    });
    await probe('last-key', async () => {
      const disabled = await change(view, control, keys(page).first(), 'key', false);
      try {
        const remaining = page.getByRole('switch', { name: /切换 mobe-e2e-local Key/, checked: true });
        await remaining.waitFor();
        assert.equal(await remaining.count(), 1);
        if (!await remaining.isDisabled()) {
          await remaining.click();
          await page.getByText(/最后一|正在使用|仍在使用/).first().waitFor();
        }
        const current = await read(control);
        assert.deepEqual(current.keys.filter(k => k.enabled).map(k => k.keyId),
          original.keys.filter(k => k.keyId !== disabled).map(k => k.keyId));
      } finally {
        const off = page.getByRole('switch', { name: /切换 mobe-e2e-local Key/, checked: false });
        assert.equal(await change(view, control, off, 'key', true), disabled);
      }
    });
    await step('action', async () => {
      await change(view, control, toggle(page), 'provider', false);
      await openTargetChat(page, 'Code');
    });
    const text = token();
    const requests = await control('requests');
    const since = view.calls.length;
    await probe('outcome', async () => {
      await submit(view, text);
      await page.getByText(/账号已停用|服务商已停用|接入已停用/).first().waitFor();
      assert.equal(await control('requests'), requests);
      assert.equal(writes(view, 'message.send', since).length, 1);
    });
    await step('recovery', async () => {
      await directory(page);
      await change(view, control, toggle(page), 'provider', true);
      verifyBinding(binding, await control('binding'), agent.agentId);
    });
    await probe('connection', async () => {
      const rows = page.locator('.model-credential').filter({ has: keys(page) });
      await rows.first().waitFor();
      assert.equal(await rows.count(), 2);
      for (const row of await rows.all()) {
        await row.locator('.model-credential__menu-wrap button').first().click();
        const check = page.getByRole('menuitem', { name: '检查账号连接' });
        if (!await check.isVisible()) {
          await page.keyboard.press('Escape');
          throw new Unavailable();
        }
        await check.click();
        const status = row.getByRole('status').filter({ hasNotText: '正在核对账号' });
        await status.waitFor();
        const result = await status.innerText();
        if (result.includes('尚未核实此账号')) {
          assert.doesNotMatch(result, /连接成功/);
          throw new Unavailable();
        }
        assert.match(result, /连接成功/);
        assert.match(result, /e2e-model/);
      }
    });
    await step('original', async () => {
      await question(view, agent);
      const [request] = writes(view, 'message.send', since).filter(call => call.params.message === text);
      if (!request?.answer?.result?.messageId) throw new Unavailable();
      const row = page.locator('li[data-message-id=' + JSON.stringify(request.answer.result.messageId) + ']');
      const retry = await available(button(row, '重查原请求'));
      const start = view.calls.length;
      await retry.click();
      await waitFor(() => writes(view, 'conversations.history', start).some(c =>
        c.answer?.result?.entries.some(e => e.replyTo?.messageId === request.answer.result.messageId &&
          e.from === agent.agentId && e.message.trim() === text)), 'original linked answer', 60_000);
      assert.equal(writes(view, 'message.send', start).length, 0);
    });
  }),
});
