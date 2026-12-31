import assert from 'node:assert/strict';
import { openContacts, openTargetChat } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import {
  available, checkOrgChange, connect, edit, field, fixture, orgRoster, publish, tab,
  hasExchange, verifyAgentSend, verifyCorrection, verifyRename, waitEvidence, waitSharedAgent, writes,
} from './support/agent-coverage.mjs';
import { question, state } from './support/agents.mjs';
import { bubble, button, token } from './support/chat.mjs';
import { receipt, run, Unavailable } from './support/runtime.mjs';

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

async function isolatedChats({ views, control, info }) {
  assert.equal(views.length, 2);
  assert.ok(info.uidA && info.uidB && info.uidA !== info.uidB);
  const agent = await state(control, 'Code');
  assert.ok(agent.agentId && agent.uri && info.org);
  assert.equal(new Set([info.org, ...info.localOrgs]).size, 3);
  const chats = [];
  for (const phase of ['before', 'after']) {
    if (phase === 'after') {
      const owner = views[0].page;
      const before = await control('cell');
      const form = await edit(owner);
      const duty = token();
      await field(form, '职责').fill(duty);
      const saved = await publish(form, control, before);
      assert.equal(saved.params.responsibility, duty);
      await owner.reload();
      const reopened = await edit(owner);
      assert.equal(await field(reopened, '职责').inputValue(), duty);
      assert.equal((await state(control, 'Code')).agentId, agent.agentId);
    }
    const directories = await waitSharedAgent(control, info.org, agent);
    for (const [i, view] of views.entries()) {
      const { page, calls } = view;
      assert.ok(orgRoster(directories[i], info.org).some(row =>
        row.targetUri === agent.uri && row.agentId === agent.agentId));
      assert.ok(!orgRoster(directories[i], info.localOrgs[i]).some(row =>
        row.targetUri === agent.uri || row.agentId === agent.agentId));
      const since = calls.length;
      await page.reload();
      await switchTo(page, '首轮验收组织');
      const actor = 'user:' + [info.uidA, info.uidB][i];
      const start = calls.length;
      const chat = await question(view, agent);
      const sends = writes(view, 'message.send', start);
      assert.equal(sends.length, 1);
      verifyAgentSend(sends[0], agent, await state(control, 'Code'), actor, chat);
      await waitEvidence(() => hasExchange(calls.slice(start), chat, agent.uri, actor), 'private exchange');
      if (phase === 'after') {
        const old = chats[i][0];
        assert.equal(chat.chat, old.chat);
        assert.equal(chat.documentId, old.documentId);
        assert.notEqual(chat.sent, old.sent);
        assert.notEqual(chat.id, old.id);
        await bubble(page, old.sent).waitFor();
        assert.equal((await bubble(page, old.id).innerText()).trim(), old.expected);
      } else chats.push([]);
      await switchTo(page, '本机对照组织');
      await button(page, '当前组织，点击切换').click();
      const chosen = page.locator('[data-org]:has([aria-current="true"])');
      assert.equal(await chosen.getAttribute('data-org'), info.localOrgs[i]);
      await page.keyboard.press('Escape');
      const back = calls.length;
      await switchTo(page, '首轮验收组织');
      await button(page, '当前组织，点击切换').click();
      assert.equal(await chosen.getAttribute('data-org'), info.org);
      await page.keyboard.press('Escape');
      await openTargetChat(page, agent.actor);
      await waitEvidence(() => hasExchange(calls.slice(back), chat, agent.uri, actor), 'history after returning');
      await bubble(page, chat.sent).waitFor();
      assert.equal((await bubble(page, chat.id).innerText()).trim(), chat.expected);
      assert.equal(writes(view, 'message.send', back).length, 0);
      chats[i].push({ ...chat, since });
    }
    for (const [i, { page, calls }] of views.entries()) {
      const own = chats[i].at(-1);
      const others = chats[1 - i];
      const ids = others.flatMap(other => [other.id, other.sent]);
      assert.notEqual(own.chat, others[0].chat);
      assert.notEqual(own.documentId, others[0].documentId);
      for (const id of ids) assert.equal(await bubble(page, id).count(), 0);
      const pages = calls.slice(own.since).filter(c => c.method === 'conversations.history' && c.answer?.ok);
      assert.ok(pages.some(c => c.params.conversationId === own.documentId &&
        c.answer.result.conversationId === own.documentId && c.answer.result.legacyConversationId === own.chat &&
        [own.id, own.sent].every(id => c.answer.result.entries.some(row => row.messageId === id))));
      assert.ok(!pages.some(c => c.answer.result.conversationId === others[0].documentId ||
        c.answer.result.legacyConversationId === others[0].chat ||
        c.answer.result.entries.some(e => ids.includes(e.messageId))));
    }
  }
}

async function profile({ step, probe }, { info, views: [view], control }) {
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
    const [directory] = await control('directory');
    const [first, second] = info.spaces.map(id => 'group-' + id);
    assert.ok(orgRoster(directory, first).some(row => row.agentId === agent.agentId));
    assert.ok(!orgRoster(directory, second).some(row => row.agentId === agent.agentId));
  });
}

async function reject(form, pattern) {
  await button(form, '检查并发布').click();
  const error = form.page().locator('.toast-host').getByText(pattern).or(
    form.getByRole('alert').filter({ hasText: pattern })).first();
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
  const binding = await control('binding');
  const originalAgent = await state(control, 'Code');
  const name = field(form, '名字');
  const duty = field(form, '职责');
  const text = token();
  const original = await name.inputValue();
  const unchanged = async () => {
    assert.equal(await duty.inputValue(), text);
    assert.deepEqual(await control('cell'), before);
    const current = await state(control, 'Code');
    assert.equal(current.agentId, originalAgent.agentId);
    assert.equal(current.displayName, originalAgent.displayName);
    assert.equal(writes(view, 'agent.cell.update').length, 0);
    assert.equal(writes(view, 'agent.rename').length, 0);
    assert.equal(writes(view, 'agent.model.configure').length, 0);
    assert.deepEqual((await control('binding')).binding, binding.binding);
  };
  await step('action', async () => {
    await duty.fill(text);
    await name.fill('');
    await reject(form, /^名字不能为空，未发布改动。$/);
    assert.equal(await name.inputValue(), '');
    await unchanged();
    await name.fill(original);
  });
  await probe('duplicate', () => fixture('validation', async ({ views: [isolated], control: read }) => {
    const separate = await edit(isolated.page);
    const prior = await read('cell');
    const other = await state(read, 'Other');
    const duplicate = other.displayName || other.actor;
    const input = field(separate, '名字');
    const priorName = await input.inputValue();
    const priorBinding = await read('binding');
    const responsibility = field(separate, '职责');
    const changed = token();
    await responsibility.fill(changed);
    await input.fill(duplicate);
    await reject(separate, /名字.*(重复|使用|已存在)|同名|名称.*(重复|使用|已存在)/);
    assert.equal(await input.inputValue(), duplicate);
    assert.equal(await responsibility.inputValue(), changed);
    assert.deepEqual(await read('cell'), prior);
    assert.deepEqual((await read('binding')).binding, priorBinding.binding);
    assert.equal(writes(isolated, 'agent.cell.update').length, 0);
    assert.equal(writes(isolated, 'agent.model.configure').length, 0);
    assert.notEqual((await state(read, 'Code')).displayName, duplicate);
    await input.fill(priorName);
    const saved = await publish(separate, read, prior);
    verifyCorrection(prior, saved, priorBinding, await read('binding'), changed);
  }));
  await probe('connections', () => fixture('single', async ({ views: [single], control: read }) => {
    const original = await read('cell');
    const empty = await edit(single.page);
    await tab(empty, '平台接入');
    await button(empty, '＋ 添加连接').click();
    await single.page.getByText(/再加一个 harness.*添加接入/).first().waitFor();
    assert.equal(await single.page.getByRole('dialog', { name: '连接' }).count(), 0);
    assert.equal(writes(single, 'agent.cell.update').length, 0);
    assert.deepEqual(await read('cell'), original);
  }));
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
    verifyCorrection(before, after, binding, await control('binding'), text);
    await view.page.reload();
    await edit(view.page);
    assert.equal(await duty.inputValue(), text);
    verifyCorrection(before, await control('cell'), binding, await control('binding'), text);
  });
  await step('no-inference', async () => assert.equal(await control('requests'), initial));
}

async function concurrent({ step, probe }, { info, views: [view], browser, control }) {
  const { page } = view;
  const other = await connect(browser, await control('second'));
  await switchTo(other.page, '测试一组');
  const form = await edit(page);
  const stale = await edit(other.page);
  const before = await control('cell');
  const original = await state(control, 'Code');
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
    const since = view.calls.length;
    const after = await publish(form, control, before);
    assert.equal(after.params.responsibility, text);
    const renamed = await receipt(view.calls, 'agent.rename', since);
    const saved = await state(control, 'Code');
    verifyRename(renamed, saved, original.agentId, 'CodeEdited');
    if (advanced) assert.equal(saved.cwd, info.folder);
    await page.reload();
    await openContacts(page);
    await page.locator('[data-contacts-group="agents"]').getByText('CodeEdited', { exact: true }).click();
    await button(page, '编辑资料').click();
    const reopened = page.getByRole('region', { name: '编辑 CodeEdited', exact: true });
    assert.equal(await field(reopened, '名字').inputValue(), 'CodeEdited');
    assert.equal(await field(reopened, '职责').inputValue(), text);
    if (advanced) {
      await button(reopened, '高级设置').click();
      assert.equal(await field(reopened, '工作目录').inputValue(), info.folder);
    }
    assert.equal((await state(control, 'Code')).agentId, original.agentId);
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
    const first = await control('cell');
    const second = await control('other-cell');
    const listings = await control('listings');
    assert.notEqual(first.cellId, second.cellId);
    assert.equal(listings[0].agentId, original.agentId);
    assert.equal(listings[1].agentId, (await state(control, 'Other')).agentId);
    for (const [index, listing] of listings.entries()) {
      assert.deepEqual(listing.orgs.filter(o => o.listed && info.spaces.includes(o.spaceId))
        .map(o => o.spaceId), [info.spaces[index]]);
    }
    const start = other.calls.length;
    const unsaved = token();
    await field(stale, '职责').fill(unsaved);
    await switchTo(other.page, '测试二组');
    await other.page.locator('.toast-host, [role="alert"], [role="dialog"]')
      .filter({ hasText: /切换组织|组织已变更|未保存的改动/ }).first().waitFor();
    const cancel = button(other.page.getByRole('dialog'), '取消');
    const cancelled = await cancel.isVisible();
    if (cancelled) await cancel.click();
    await button(other.page, '当前组织，点击切换').click();
    const active = other.page.locator('[data-org]:has([aria-current="true"])');
    const orgId = await active.getAttribute('data-org');
    await other.page.keyboard.press('Escape');
    const [from, to] = info.spaces.map(id => 'group-' + id);
    checkOrgChange(cancelled, orgId, from, to);
    if (cancelled) {
      assert.equal(await field(stale, '职责').inputValue(), unsaved);
    } else {
      await stale.waitFor({ state: 'hidden' });
    }
    const [directory] = await control('directory');
    for (const [index, org] of [from, to].entries()) {
      const rows = orgRoster(directory, org);
      assert.ok(rows.some(row => row.agentId === listings[index].agentId));
      assert.ok(!rows.some(row => row.agentId === listings[1 - index].agentId));
    }
    assert.equal(writes(other, 'agent.cell.update', start).length, 0);
    assert.equal(writes(other, 'agent.rename', start).length, 0);
    assert.deepEqual(await control('cell'), first);
    assert.deepEqual(await control('other-cell'), second);
    assert.deepEqual(await control('listings'), listings);
  });
}

await run({
  'F17.03': async evidence => {
    await evidence.probe('identities', () => fixture('isolation', isolatedChats));
    await fixture('edit', context => profile(evidence, context));
  },
  'F17.09': evidence => fixture('validation', context => validation(evidence, context)),
  'F17.13': evidence => fixture('conflict', context => concurrent(evidence, context)),
});
