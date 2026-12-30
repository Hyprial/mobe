import assert from 'node:assert/strict';
import { openContacts, openTargetChat } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { available, connect, edit, field, fixture, publish, tab, writes } from './support/agent-coverage.mjs';
import { question, state } from './support/agents.mjs';
import { bubble, button, token } from './support/chat.mjs';
import { run, Unavailable } from './support/runtime.mjs';

async function switchTo(page, label) {
  await button(page, '当前组织，点击切换').click();
  const menu = page.getByRole('group', { name: '切换组织' });
  const choice = menu.locator('[data-org]').filter({ hasText: label }).getByRole('button').first();
  await choice.waitFor();
  if (await choice.getAttribute('aria-current') === 'true') await page.keyboard.press('Escape');
  else await choice.click();
  await menu.waitFor({ state: 'hidden' });
}

async function scope(page, form) {
  const org = await available(form.getByRole('combobox', { name: '所属组织' }));
  await org.click();
  await page.getByRole('option', { name: '测试一组' }).click();
  await form.getByText(/权限|可见范围/).first().waitFor();
  return org;
}

async function profile({ step, probe }, { views: [view], control }) {
  const { page } = view;
  const agent = await state(control, 'Code');
  const previous = await question(view, agent);
  const before = await control('cell');
  const form = await edit(page);
  const duty = field(form, '职责');
  const text = token();
  await step('cancel', async () => {
    const original = await duty.inputValue();
    await duty.fill('取消编辑');
    await button(form, '放弃改动').click();
    await waitFor(async () => await duty.inputValue() === original, 'draft discarded');
    assert.deepEqual(await control('cell'), before);
    assert.equal(writes(view, 'agent.cell.update').length, 0);
  });
  let selected;
  await step('action', async () => {
    await duty.fill(text);
    const change = button(form, '更换头像');
    if (await change.isVisible()) {
      await change.click();
      const shape = page.getByRole('group', { name: '形状' }).getByRole('button', { pressed: false }).first();
      selected = await shape.innerText();
      await shape.click();
      await button(page, '完成').click();
      assert.equal(await duty.inputValue(), text);
    }
    const after = await publish(form, control, before);
    assert.equal(after.params.responsibility, text);
  });
  await step('outcome', async () => {
    await page.reload();
    await edit(page);
    assert.equal(await duty.inputValue(), text);
    assert.equal((await state(control, 'Code')).agentId, agent.agentId);
  });
  await probe('avatar', async () => {
    if (!selected) throw new Unavailable();
    await button(form, '更换头像').click();
    await page.getByRole('group', { name: '形状' }).getByRole('button', {
      name: selected, exact: true, pressed: true,
    }).waitFor();
    await button(page, '完成').click();
  });
  const history = async () => {
    await openTargetChat(page, 'Code');
    await bubble(page, previous.sent).waitFor();
    assert.equal((await bubble(page, previous.id).innerText()).trim(), previous.expected);
  };
  await step('history', async () => {
    await page.reload();
    for (const label of ['测试一组', '测试二组']) {
      await switchTo(page, label);
      await history();
    }
  });
  await step('recovery', async () => {
    await edit(page);
    const org = await scope(page, form);
    await button(form, '放弃改动').click();
    assert.ok(!(await org.innerText()).includes('测试一组'));
    await scope(page, form);
    await button(form, '检查并发布').click();
    await button(page, '发布').click();
    await button(form, '返回对话').click();
    await switchTo(page, '测试一组');
    await history();
    await switchTo(page, '测试二组');
    await openContacts(page);
    const list = page.locator('[data-contacts-group="agents"]');
    await list.waitFor();
    assert.equal(await list.getByText('Code', { exact: true }).count(), 0);
  });
}

async function reject(form, pattern) {
  await button(form, '检查并发布').click();
  const error = form.getByRole('alert').filter({ hasText: pattern });
  const confirm = button(form, '发布');
  await error.or(confirm).first().waitFor();
  if (!await error.isVisible() && await confirm.isEnabled()) await confirm.click();
  await error.first().waitFor();
  const back = button(form, '返回修改');
  if (await back.isVisible()) await back.click();
}

async function validation({ step, probe }, { info, views: [view], control }) {
  const form = await edit(view.page);
  const before = await control('cell');
  const initial = await control('requests');
  const name = field(form, '名字');
  const duty = field(form, '职责');
  const text = token();
  const original = await name.inputValue();
  const unchanged = async () => {
    assert.equal(await duty.inputValue(), text);
    assert.deepEqual(await control('cell'), before);
  };
  await step('action', async () => {
    await duty.fill(text);
    await name.fill('');
    await reject(form, /名字|名称|必填/);
    await unchanged();
    await name.fill(original);
  });
  await probe('connections', async () => {
    await tab(form, '平台接入');
    try {
      await button(form, '＋ 添加连接').click();
      await view.page.getByText(/再加一个 harness.*添加接入/).first().waitFor();
      assert.equal(await view.page.getByRole('dialog', { name: '连接' }).count(), 0);
      assert.equal(writes(view, 'agent.cell.update').length, 0);
    } finally {
      await tab(form, '身份');
    }
    await unchanged();
  });
  await probe('path', async () => {
    await tab(form, '运行');
    try {
      const cwd = await available(field(form, '工作目录'));
      if (!await cwd.isEditable()) throw new Unavailable();
      await cwd.fill(info.missing);
      await reject(form, /路径|目录|访问/);
      assert.equal(await cwd.inputValue(), info.missing);
      await cwd.fill(info.folder);
    } finally {
      await tab(form, '身份');
    }
  });
  await step('outcome', unchanged);
  await step('recovery', async () => {
    const after = await publish(form, control, before);
    assert.equal(after.params.responsibility, text);
    assert.deepEqual(after.members, before.members);
  });
  await step('no-inference', async () => assert.equal(await control('requests'), initial));
}

async function concurrent({ step, probe }, { info, views: [view], browser, control }) {
  const { page } = view;
  const other = await connect(browser, await control('second'));
  const form = await edit(page);
  const stale = await edit(other.page);
  const before = await control('cell');
  const text = token();
  const draft = token();
  await step('action', async () => {
    await field(stale, '职责').fill(draft);
    await field(form, '职责').fill(text);
    await field(form, '名字').fill('CodeEdited');
  });
  let advanced = false;
  await probe('advanced', async () => {
    const expand = await available(button(form, '高级设置'));
    await expand.click();
    const cwd = field(form, '工作目录');
    await cwd.fill(info.folder);
    assert.ok((await cwd.boundingBox()).y > (await expand.boundingBox()).y);
    await expand.click();
    await cwd.waitFor({ state: 'hidden' });
    await expand.click();
    assert.equal(await cwd.inputValue(), info.folder);
    advanced = true;
  });
  await step('outcome', async () => {
    const after = await publish(form, control, before);
    assert.equal(after.params.responsibility, text);
    const saved = await state(control, 'Code');
    assert.equal(saved.displayName, 'CodeEdited');
    if (advanced) assert.equal(saved.cwd, info.folder);
  });
  await step('conflict', async () => {
    await button(stale, '检查并发布').click();
    await button(stale, '发布').click();
    await stale.getByRole('alert').filter({ hasText: /版本冲突/ }).waitFor();
    assert.equal((await control('cell')).params.responsibility, text);
  });
  await step('recovery', async () => {
    await button(stale, '刷新').click();
    await stale.getByText(/草稿保留|请核对/).first().waitFor();
    await button(stale, '返回修改').click();
    assert.equal(await field(stale, '职责').inputValue(), draft);
    await button(stale, '放弃改动').click();
    assert.equal(await field(stale, '职责').inputValue(), text);
    assert.equal((await control('cell')).revision, before.revision + 1);
  });
  await step('scope', async () => {
    await scope(other.page, stale);
    await button(stale, '放弃改动').click();
    assert.equal((await control('cell')).revision, before.revision + 1);
  });
}

await run({
  'F17.03': evidence => fixture('edit', context => profile(evidence, context)),
  'F17.09': evidence => fixture('validation', context => validation(evidence, context)),
  'F17.13': evidence => fixture('conflict', context => concurrent(evidence, context)),
});
