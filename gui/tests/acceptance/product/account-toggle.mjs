import assert from 'node:assert/strict';
import { openTargetChat } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { available, disabledOutcome, fixture, keyForLabel, verifyNoResend, writes } from './support/agent-coverage.mjs';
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
    const initial = await question(view, agent);
    await directory(page);
    const original = await read(control);
    assert.equal(original.keys.length, 2);
    assert.equal(new Set(original.keys.map(k => k.keyId)).size, 2);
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
    let target;
    let failure;
    await probe('outcome', async () => {
      const { params, result } = await submit(view, text);
      assert.equal(result.conversationId, initial.chat);
      assert.ok([agent.agentId, agent.uri, agent.actor].includes(params.to?.[0]));
      assert.equal(writes(view, 'message.send', since).length, 1);
      target = { ...initial, sent: result.messageId, agentId: agent.agentId, key: params.idempotencyKey };
      const original = page.locator('li[data-message-id=' + JSON.stringify(target.sent) + ']');
      const disabled = original.getByText('模型账号已停用，本次提问未完成', { exact: false });
      const inspect = () => disabledOutcome(view.calls.slice(since), target);
      for (let i = 0; i < 30 && !inspect(); i++) await new Promise(resolve => setTimeout(resolve, 250));
      if (!inspect()) {
        assert.equal(await disabled.count(), 0);
        throw new Unavailable();
      }
      await disabled.waitFor();
      assert.equal(await control('requests'), requests);
      failure = inspect();
      assert.ok(failure);
    });
    const recovery = view.calls.length;
    await step('recovery', async () => {
      await directory(page);
      await change(view, control, toggle(page), 'provider', true);
      verifyBinding(binding, await control('binding'), agent.agentId);
      verifyNoResend(view.calls.slice(recovery));
    });
    await probe('connection', async () => {
      const rows = page.locator('.model-credential').filter({ has: keys(page) });
      await rows.first().waitFor();
      assert.equal(await rows.count(), 2);
      const labels = await rows.locator('.model-credential__id').allInnerTexts();
      if (new Set(labels).size !== 2 || labels.some(label => !label.trim())) throw new Unavailable();
      const checked = new Set();
      for (const row of await rows.all()) {
        const label = await row.locator('.model-credential__id').innerText();
        const keyId = keyForLabel(original.keys, label);
        const others = rows.filter({ hasNot: page.getByText(label, { exact: true }) });
        const before = await others.getByRole('status').allInnerTexts();
        const start = view.calls.length;
        await row.locator('.model-credential__menu-wrap button').first().click();
        const check = page.getByRole('menuitem', { name: '检查账号连接' });
        if (!await check.isVisible()) {
          await page.keyboard.press('Escape');
          throw new Unavailable();
        }
        await check.click();
        const status = row.getByRole('status').filter({ hasNotText: '正在核对账号' });
        await waitFor(async () => await status.isVisible() ||
          await row.getByText(/尚未核实此账号/).isVisible(), 'credential check result');
        if (!await status.isVisible()) throw new Unavailable();
        const result = await status.innerText();
        if (result.includes('尚未核实此账号')) {
          assert.doesNotMatch(result, /连接成功/);
          throw new Unavailable();
        }
        assert.match(result, /连接成功/);
        assert.match(result, /e2e-model/);
        const reads = writes(view, 'user.provider.models', start);
        if (!reads.length || reads.some(c => !c.params.keyId)) throw new Unavailable();
        assert.equal(reads.length, 1);
        assert.equal(reads[0].params.provider, provider);
        assert.equal(reads[0].params.keyId, keyId);
        assert.equal(reads[0].answer?.ok, true);
        assert.equal(keyForLabel(original.keys, await row.locator('.model-credential__id').innerText()), keyId);
        assert.deepEqual(await others.getByRole('status').allInnerTexts(), before);
        assert.ok(!checked.has(keyId));
        checked.add(keyId);
      }
      assert.equal(checked.size, 2);
    });
    await step('original', async () => {
      verifyNoResend(view.calls.slice(recovery));
      if (!target || !failure) throw new Unavailable();
      await openTargetChat(page, agent.actor);
      const row = page.locator('li[data-message-id=' + JSON.stringify(target.sent) + ']');
      for (let i = 0; i < 2; i++) {
        const start = view.calls.length;
        await button(row, '重新核对').click();
        await waitFor(() => writes(view, 'conversations.history', start)
          .some(c => c.params.conversationId === target.documentId && c.answer), 'original execution read');
        assert.deepEqual(disabledOutcome(view.calls.slice(start), target), failure);
        assert.deepEqual(disabledOutcome(view.calls.slice(since), target), failure);
        await row.getByText('模型账号已停用，本次提问未完成', { exact: false }).waitFor();
        verifyNoResend(view.calls.slice(recovery));
        assert.equal(await control('requests'), requests);
      }
      const retry = await question(view, agent, token(), undefined, false);
      assert.equal(retry.documentId, target.documentId);
      assert.notEqual(retry.sent, target.sent);
      const sends = writes(view, 'message.send', recovery);
      assert.equal(sends.length, 1);
      assert.ok(target.key && sends[0].params.idempotencyKey && target.key !== sends[0].params.idempotencyKey);
      assert.equal(sends[0].answer.result.messageId, retry.sent);
    });
  }),
});
