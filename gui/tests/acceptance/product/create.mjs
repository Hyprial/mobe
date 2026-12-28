import assert from 'node:assert/strict';
import { chatPage, openFromPlus, openTargetChat } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { button, messages, submit } from './support/chat.mjs';
import { addHarness, command, panel, question, state, toggle, verifyCreated, verifyStart } from './support/agents.mjs';
import { receipt, run } from './support/runtime.mjs';
import { fixture } from './support/fixture-3179.mjs';

const field = (editor, name) => editor.getByRole('textbox', { name, exact: true });
const tab = (editor, name) => editor.getByRole('tab', { name, exact: true }).click();

async function form(page, name, duty) {
  await openFromPlus(page, '创建 Agent', 'agent-create');
  const editor = page.getByRole('region', { name: '创建 Agent', exact: true });
  await field(editor, '名字').fill(name);
  if (duty) await field(editor, '职责').fill(duty);
  return editor;
}

async function draft({ info, views: [{ page, calls }] }, probe) {
  const editor = await form(page, 'Draft', '核对资料');
  await tab(editor, '运行');
  await field(editor, '工作目录').fill(info.folder);
  const accounts = page.getByRole('dialog', { name: '添加本机模型账号' });
  await button(editor, '添加本机模型账号').click();
  await accounts.waitFor();
  await page.keyboard.press('Escape');
  await accounts.waitFor({ state: 'hidden' });
  assert.equal(await field(editor, '工作目录').inputValue(), info.folder);
  await tab(editor, '身份');
  assert.equal(await field(editor, '名字').inputValue(), 'Draft');
  assert.equal(await field(editor, '职责').inputValue(), '核对资料');
  assert.equal(calls.filter(c => c.method === 'agent.create').length, 0);
  await probe('add-account', () => addAccount(page, editor, info, calls));
}

async function addAccount(page, editor, info, calls) {
  await tab(editor, '运行');
  await button(editor, '添加本机模型账号').click();
  const accounts = page.getByRole('dialog', { name: '添加本机模型账号' });
  const consent = button(accounts, '允许并读取服务商');
  const add = button(accounts, '添加供应商');
  await consent.or(add).first().waitFor();
  if (await consent.isVisible()) await consent.click();
  await add.click();
  await button(page, '自定义供应商').click();
  const dialog = page.getByRole('dialog', { name: '自定义供应商' });
  await field(dialog, '名称').fill('mobe-e2e-local');
  await field(dialog, 'ID').fill('mobe-e2e-local');
  await field(dialog, 'Base URL').fill(info.url);
  await dialog.getByLabel('API 密钥').fill('local-product-test-only');
  await field(dialog, '模型').fill('e2e-model');
  await button(dialog, '保存').click();
  await dialog.waitFor({ state: 'hidden' });
  if (await accounts.isVisible()) await page.keyboard.press('Escape');
  await editor.getByText(/mobe-e2e-local/).first().waitFor();
  assert.ok(await button(editor, '创建').isEnabled());
  assert.equal(calls.filter(c => c.method === 'agent.create').length, 0);
}

async function creation(view, editor, name) {
  const since = view.calls.length;
  await button(editor, '创建').click();
  const { params, result } = await receipt(view.calls, 'agent.create', since);
  assert.equal(params.name, name);
  assert.equal(result.created, true);
  assert.equal(result.agent.actor, name);
  assert.ok(result.agent.agentId);
  return { since, id: result.agent.agentId };
}

async function approve(page, folder) {
  const dialog = page.getByRole('dialog', { name: '允许 Pi 在此目录运行？', exact: true });
  await dialog.waitFor({ timeout: 30_000 });
  if (folder) assert.ok((await dialog.innerText()).includes(folder));
  await button(dialog, '允许并启动').click();
}

async function create(view, control, name, duty, evidence) {
  const { page, calls } = view;
  const editor = await form(page, name, duty);
  if (duty) {
    await evidence.probe('organisation', async () => {
      const org = editor.getByRole('combobox', { name: '所属组织' });
      await org.click();
      await page.getByRole('option', { name: '首轮验收组织' }).click();
      assert.ok((await org.innerText()).includes('首轮验收组织'));
    });
  }
  await tab(editor, '运行');
  if (!duty) {
    await evidence.probe('defaults', async () => {
      await editor.getByText(/本机运行|当前电脑/).first().waitFor();
      await editor.getByText(/mobe-e2e-local/).first().waitFor();
      await editor.getByText(/e2e-model/).first().waitFor();
    });
  }
  await addHarness(page);
  assert.ok(await editor.getByRole('switch', { name: '创建后立即启动' }).isChecked());
  const { since, id } = await creation(view, editor, name);
  await approve(page);
  const { params, result } = await receipt(calls, 'agent.start', since);
  verifyStart(params, result, id);
  if (!duty) {
    await evidence.probe('feedback', async () => {
      const notice = page.getByRole('status').filter({ hasText: /已创建|创建成功/ });
      await notice.waitFor();
      const bounds = await page.getByRole('main').boundingBox();
      const result = await notice.boundingBox();
      assert.ok(Math.abs(result.x + result.width / 2 - bounds.x - bounds.width / 2) <= 12);
    });
  }
  const heading = chatPage(page).getByRole('heading', { name, exact: true });
  if (!duty) await evidence.probe('open-chat', () => heading.waitFor());
  if (!await heading.isVisible()) await button(page, '开始对话').click();
  await heading.waitFor();
  assert.equal(calls.slice(since).filter(c => c.method === 'agent.create').length, 1);
  const agent = await state(control, name);
  assert.equal(agent.agentId, id);
  await question(view, agent, undefined, undefined, false);
  return { agent, harness: params.harness };
}

async function directory({ probe }, { info, views: [view], control }) {
  const { page, calls } = view;
  const editor = await form(page, 'Folder', '核对资料');
  await tab(editor, '运行');
  const cwd = field(editor, '工作目录');
  await cwd.fill(info.restricted);
  const since = calls.length;
  await button(editor, '创建').click();
  await probe('invalid-directory', async () => {
    const hint = cwd.locator('..').getByRole('alert');
    await hint.waitFor();
    assert.match(await hint.innerText(), /目录|权限|路径/);
    assert.ok((await hint.boundingBox()).y >= (await cwd.boundingBox()).y + (await cwd.boundingBox()).height);
    assert.equal(await cwd.inputValue(), info.restricted);
    await tab(editor, '身份');
    assert.equal(await field(editor, '名字').inputValue(), 'Folder');
    assert.equal(await field(editor, '职责').inputValue(), '核对资料');
    assert.ok(!(await control('state')).some(a => a.actor === 'Folder'));
    assert.ok(!calls.slice(since).some(c => c.method === 'agent.start'));
  });
  if (!await editor.isVisible() || (await control('state')).some(a => a.actor === 'Folder')) return;
  await probe('correct-directory', async () => {
    await tab(editor, '运行');
    await cwd.fill(info.folder);
    const { id } = await creation(view, editor, 'Folder');
    const row = await state(control, 'Folder');
    assert.equal(row.agentId, id);
    assert.equal(row.cwd, info.folder);
  });
}

async function startup({ probe }, { info, views: [view], control }) {
  const { page, calls } = view;
  let id;
  let code;
  const since = calls.length;
  try {
    const failed = await probe('start-failure', async () => {
      const editor = await form(page, 'Retry', '核对资料');
      await tab(editor, '运行');
      await field(editor, '工作目录').fill(info.folder);
      await addHarness(page);
      const created = await creation(view, editor, 'Retry');
      id = created.id;
      assert.equal(await control('disconnect-folder'), false);
      await approve(page, info.folder);
      const starts = () => calls.slice(since).filter(c => c.method === 'agent.start');
      await waitFor(() => starts()[0]?.answer, 'first start result');
      assert.equal(starts().length, 1);
      assert.equal(starts()[0].params.name, id);
      const { answer } = starts()[0];
      assert.equal(answer.ok, false);
      code = answer.code;
      assert.equal(code, 'HARNESS_CWD_MISSING');
      assert.equal((await state(control, 'Retry')).agentId, id);
      const notice = page.getByRole('alert').or(page.getByRole('status')).filter({ hasText: '已创建 Retry' });
      await notice.waitFor();
      const message = await notice.innerText();
      assert.match(message, /启动.*(未完成|失败)|未启动/);
      assert.match(message, /目录/);
      assert.ok(!message.includes(code));
    });
    if (!failed) return;
    const details = await probe('next-step', async () => {
      if (!await chatPage(page).getByRole('heading', { name: 'Retry', exact: true }).isVisible()) {
        await button(page, '开始对话').click();
      }
      await chatPage(page).getByRole('heading', { name: 'Retry', exact: true }).waitFor();
      await button(chatPage(page), '查看详情').click();
      const dialog = page.getByRole('dialog').filter({ hasText: /目录/ });
      await button(dialog, '修改工作目录').waitFor();
      assert.ok(!(await dialog.innerText()).includes(code));
    });
    await probe('diagnostics', async () => {
      await page.getByText(/诊断信息/).first().click();
      await page.getByText(code, { exact: false }).first().waitFor();
      await page.keyboard.press('Escape');
    });
    if (!details) return;
    const repaired = await probe('repair-directory', async () => {
      await button(page, '修改工作目录').click();
      const cwd = field(page, '工作目录');
      await cwd.fill(info.restricted);
      await button(page, '保存').click();
      await cwd.locator('..').getByRole('alert').filter({ hasText: /权限|目录|访问/ }).waitFor();
      assert.equal(await cwd.inputValue(), info.restricted);
      assert.equal((await state(control, 'Retry')).cwd, info.folder);
      await cwd.fill(info.repaired);
      await button(page, '保存').click();
      await waitFor(async () => (await state(control, 'Retry')).cwd === info.repaired, 'saved directory');
      assert.equal(calls.slice(since).filter(c => c.method === 'agent.start').length, 1);
      assert.equal(calls.slice(since).filter(c => c.method === 'agent.create').length, 1);
    });
    if (!repaired) return;
    await probe('retry-start', async () => {
      const retry = calls.length;
      await button(page, '重新启动').click();
      await waitFor(async () => calls.slice(retry).some(c => c.method === 'agent.start') ||
        await button(page, '允许并启动').isVisible(), 'retry or consent');
      if (await button(page, '允许并启动').isVisible()) await approve(page, info.repaired);
      const { params, result } = await receipt(calls, 'agent.start', retry);
      verifyStart(params, result, id, info.repaired);
      const reload = calls.length;
      await page.reload();
      await waitFor(() => calls.slice(reload).some(c => c.method === 'agent.list' && c.answer?.ok &&
        c.answer.result.agents.some(row => row.agentId === id && row.cwd === info.repaired)), 'reloaded Agent');
      const agent = await state(control, 'Retry');
      assert.equal(agent.agentId, id);
      await question(view, agent);
      assert.equal(calls.slice(since).filter(c => c.method === 'agent.create').length, 1);
      assert.equal(calls.slice(retry).filter(c => c.method === 'agent.start').length, 1);
    });
  } finally {
    if (id) assert.equal(await control('restore-folder'), true);
  }
}

async function independent({ probe }, view, code, review) {
  const { page, calls } = view;
  const stopped = await probe('independent-stop', async () => {
    await panel(page, code.actor);
    assert.ok(await toggle(page).isChecked());
    const since = calls.length;
    await command(page, '停用', toggle(page));
    const { params } = await receipt(calls, 'agent.stop', since);
    assert.equal(params.name, code.agentId);
    await waitFor(async () => !await toggle(page).isChecked(), 'created Agent stopped');
    await question(view, review);
    assert.equal(calls.slice(since).filter(c => c.method === 'agent.stop').length, 1);
  });
  if (!stopped) return;
  await probe('independent-start', async () => {
    await panel(page, code.actor);
    const since = calls.length;
    await command(page, '恢复', toggle(page));
    await approve(page, code.cwd);
    const { params, result } = await receipt(calls, 'agent.start', since);
    verifyStart(params, result, code.agentId, code.cwd);
    await question(view, code);
    await question(view, review);
    assert.equal(calls.slice(since).filter(c => c.method === 'agent.start').length, 1);
  });
}

async function assistant({ info, views: [view], control }) {
  const { page, calls } = view;
  await openTargetChat(page, info.main);
  const original = await control('state');
  assert.ok(!original.some(row => row.actor === 'Notes'));
  const since = calls.length;
  const writes = () => calls.slice(since).filter(c => c.method === 'agent.create');
  await submit(view, '请创建 Agent Notes，职责是核对资料，资料路径为 ' + info.folder + '，请先给出方案。');
  const dialog = page.getByRole('dialog').filter({ hasText: 'Notes' });
  const answer = messages(page).and(page.locator('[data-author="other"]')).filter({ hasText: 'Notes' });
  await dialog.or(answer).first().waitFor({ timeout: 60_000 });
  const plan = await dialog.isVisible() ? dialog : answer;
  const text = await plan.innerText();
  assert.ok(text.includes('核对资料') && text.includes(info.folder));
  const pending = await control('state');
  assert.deepEqual(pending.map(a => a.agentId).sort(), original.map(a => a.agentId).sort());
  assert.equal(writes().length, 0);
  await button(plan, '确认创建').click();
  await receipt(calls, 'agent.create', since);
  if (plan === dialog) await dialog.waitFor({ state: 'hidden' });
  const duty = await control('duty');
  verifyCreated(original, pending, writes(), await control('state'), duty, info.folder);
}

await run({
  'F17.01': async evidence => {
    const { step, probe } = evidence;
    await probe('draft', () => fixture('draft', data => draft(data, probe)));

    await fixture('create', async data => {
      const { control, views: [view] } = data;
      await directory(evidence, data);
      await view.page.reload();
      await startup(evidence, data);
      evidence.combine('recovery', 'draft', 'add-account', 'invalid-directory', 'correct-directory',
        'start-failure', 'next-step', 'diagnostics', 'repair-directory', 'retry-start');
      await view.page.reload();
      await probe('assistant', () => assistant(data));
      await view.page.reload();
      const code = await step('action', () => create(view, control, 'Code', '', evidence));
      const review = await step('two-running', async () => {
        const other = await create(view, control, 'Review', '核对资料', evidence);
        await question(view, code.agent);
        return other;
      });
      await step('same-harness', async () => {
        assert.notEqual(code.agent.agentId, review.agent.agentId);
        assert.equal(code.harness, 'pi');
        assert.equal(review.harness, code.harness);
      });
      await step('outcome', async () => {
        const one = await question(view, code.agent);
        const two = await question(view, review.agent);
        assert.notEqual(one.chat, two.chat);
        assert.notEqual(one.id, two.id);
        const starts = view.calls.filter(c => c.method === 'agent.start' &&
          [code.agent.agentId, review.agent.agentId].includes(c.params.name));
        assert.equal(starts.length, 2);
      });
      await independent(evidence, view, code.agent, review.agent);
    });
  },
});
