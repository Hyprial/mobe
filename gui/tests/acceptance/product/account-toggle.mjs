import assert from 'node:assert/strict';
import { openTargetChat } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { reviewDisable, monitorOriginal, waitKeyResult, disabledOutcome, fixture, keyForLabel, recheckDisabled, verifyAgentSend, verifyNoResend, verifyReadOnly, writes } from './support/agent-coverage.mjs';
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

async function change(view, control, item, scope, enabled, keyId) {
  const since = view.calls.length;
  assert.equal(await item.isChecked(), !enabled);
  let params;
  if (enabled) {
    await item.click();
    ({ params } = await receipt(view.calls, 'user.provider.setEnabled', since));
    assert.equal(params.impactVersion, undefined);
  } else {
    params = await reviewDisable(view, item, { provider, scope, ...(keyId ? { keyId } : {}) });
  }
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
    const [first] = writes(view, 'message.send');
    const actor = first.answer.result.actingPrincipal;
    verifyAgentSend(first, agent, await state(control, 'Code'), actor, initial);
    await directory(page);
    const original = await read(control);
    assert.equal(original.keys.length, 2);
    assert.equal(new Set(original.keys.map(k => k.keyId)).size, 2);
    assert.ok(original.keys.every(k => k.enabled));
    await probe('dependencies', async () => {
      const before = view.calls.length;
      const labels = page.locator('.model-credential').filter({ has: keys(page) }).locator('.model-credential__id');
      const originalLabels = await labels.allInnerTexts();
      assert.equal(originalLabels.length, 2);
      await reviewDisable(view, toggle(page), { provider, scope: 'provider' }, async (dialog, result) => {
        const model = binding.binding.configuration.model;
        assert.ok(result.affected.some(row => row.agentId === agent.agentId &&
          row.member === binding.member && row.model === model));
        await dialog.getByRole('listitem').filter({ hasText: [agent.agentId, binding.member, model].join(' · ') }).waitFor();
      });
      await keys(page).first().waitFor();
      assert.deepEqual(await labels.allInnerTexts(), originalLabels);
      assert.equal(await toggle(page).isChecked(), true);
      assert.deepEqual(await read(control), original);
      verifyReadOnly(view.calls.slice(before));
    });
    await probe('last-key', async () => {
      const first = page.locator('.model-credential').filter({ has: keys(page) }).first();
      const keyId = keyForLabel(original.keys, await first.locator('.model-credential__id').innerText());
      const disabled = await change(view, control, first.getByRole('switch'), 'key', false, keyId);
      try {
        const remaining = page.getByRole('switch', { name: /切换 mobe-e2e-local Key/, checked: true });
        await waitFor(async () => await remaining.count() === 1, 'one enabled Key after refresh');
        assert.equal(await remaining.count(), 1);
        if (!await remaining.isDisabled()) {
          const other = original.keys.find(key => key.keyId !== disabled);
          await reviewDisable(view, remaining, { provider, scope: 'key', keyId: other.keyId }, async (dialog, result) => {
            assert.equal(result.lastEnabled, 'yes');
            await dialog.getByText('这是该服务商最后一个启用的凭据。', { exact: true }).waitFor();
          });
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
      const sends = writes(view, 'message.send', since);
      assert.equal(sends.length, 1);
      target = { ...initial, sent: result.messageId, agentId: agent.agentId, uri: agent.uri, actor, key: params.idempotencyKey };
      verifyAgentSend(sends[0], agent, await state(control, 'Code'), actor, target);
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
        await waitKeyResult(view, start, provider, keyId, async () => await status.isVisible() ||
          await row.getByText(/尚未核实此账号/).isVisible());
        if (!await status.isVisible()) throw new Unavailable();
        const result = await status.innerText();
        if (result.includes('尚未核实此账号')) {
          assert.doesNotMatch(result, /连接成功/);
          throw new Unavailable();
        }
        assert.match(result, /连接成功/);
        assert.match(result, /e2e-model/);
        assert.equal(keyForLabel(original.keys, await row.locator('.model-credential__id').innerText()), keyId);
        assert.deepEqual(await others.getByRole('status').allInnerTexts(), before);
        assert.ok(!checked.has(keyId));
        checked.add(keyId);
      }
      assert.equal(checked.size, 2);
    });
    const recheckAndRetry = async inspect => {
      await openTargetChat(page, agent.actor);
      const row = page.locator('li[data-message-id=' + JSON.stringify(target.sent) + ']');
      const beforeChecks = view.calls.length;
      for (let i = 0; i < 2; i++) {
        await recheckDisabled(view.calls, target, failure, () => button(row, '重新核对').click());
        if (!inspect()) throw new Unavailable();
        await row.getByText('模型账号已停用，本次提问未完成', { exact: false }).waitFor();
        verifyNoResend(view.calls.slice(recovery));
        assert.equal(await control('requests'), requests);
        verifyReadOnly(view.calls.slice(beforeChecks));
      }
      const retry = await question(view, agent, token(), undefined, false);
      assert.equal(retry.documentId, target.documentId);
      assert.notEqual(retry.sent, target.sent);
      const sends = writes(view, 'message.send', recovery);
      assert.equal(sends.length, 1);
      assert.ok(target.key && sends[0].params.idempotencyKey && target.key !== sends[0].params.idempotencyKey);
      verifyAgentSend(sends[0], agent, await state(control, 'Code'), actor, retry);
    };
    await step('original', async () => {
      verifyNoResend(view.calls.slice(recovery));
      await monitorOriginal(view.calls, since, target, failure, recheckAndRetry);
    });
  }),
});
