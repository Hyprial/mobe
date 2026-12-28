import assert from 'node:assert/strict';
import { openTargetChat } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { bubble, button, group, ids, submit, token } from './support/chat.mjs';
import { addHarness, command, lostResponse, panel, preserved, question, running, state, verifyBinding, verifyHistory } from './support/agents.mjs';
import { receipt } from './support/runtime.mjs';
import { fixture } from './support/fixture-3179.mjs';

const configuration = ({ agentId, provider, model, preferredHarness, harnessArgs }) =>
  ({ agentId, provider, model, preferredHarness, harnessArgs });

async function profile(page) {
  const header = page.locator('.agent-panel__head');
  const title = await header.getByRole('heading').innerText();
  const avatar = await header.locator('.ui-avatar[data-kind="agent"]').evaluate(node => ({
    shape: node.dataset.shape, hue: node.dataset.hue,
    image: node.querySelector('img')?.getAttribute('src'),
    initial: node.querySelector('.ui-avatar__initial')?.textContent,
  }));
  assert.ok(avatar.image || avatar.initial || (avatar.shape && avatar.hue));
  return { title, avatar };
}

async function verifyScope(dialog) {
  const clear = await dialog.getByRole('list', { name: '会清除' }).innerText();
  const keep = await dialog.getByRole('list', { name: '会保留' }).innerText();
  assert.match(clear, /私聊/);
  assert.match(clear, /上下文/);
  assert.doesNotMatch(clear, /模型|工作目录|启动参数|harness/i);
  assert.match(keep, /配置|模型/);
  assert.match(keep, /工作目录|文件/);
}

async function preview(view, { actor, agentId, main, uri }) {
  const { page, calls } = view;
  await panel(page, actor);
  const since = calls.length;
  await command(page, main ? '重置主助手' : '重置 Agent', button(page, '重置'));
  const dialog = page.getByRole('dialog', { name: '重置 ' + actor, exact: true });
  await dialog.getByRole('list', { name: '会清除' }).waitFor();
  await dialog.getByRole('list', { name: '会保留' }).waitFor();
  const { params, result } = await receipt(calls, 'agent.reset.preview', since);
  assert.equal(params.name, agentId);
  assert.equal(result.actor, uri);
  assert.equal(result.agent, actor);
  assert.equal(result.main, main);
  assert.ok(result.operationId);
  return { dialog, operationId: result.operationId };
}

async function verifyAccess(control) {
  const access = (await control('access')).find(item => item.provider === 'mobe-e2e-local');
  assert.ok(access?.enabled && access.keys.some(key => key.enabled));
  return access.keys.map(key => key.keyId).sort();
}

async function reconfigure(page, actor) {
  const setup = page.getByRole('button', { name: /开始设置|选一个 harness/ });
  await setup.click();
  await page.getByRole('button', { name: /^(取消|返回|返回对话)$/ }).first().click();
  await page.getByRole('heading', { name: actor, exact: true }).waitFor();
  await setup.click();
  await addHarness(page, true);
  await button(page, '检查并发布').click();
  await button(page, '保存并启动').click();
  await button(page, '允许并启动').click();
}

export async function reset({ step, probe, combine }, { info, control, views: [view] }, main) {
  const { page, calls } = view;
  const name = info.main ?? 'Code';
  const before = await state(control, name);
  assert.equal(before.main, main);
  const access = main ? await verifyAccess(control) : null;
  const cell = await control('cell');
  const grants = main ? null : await control('grants');
  const binding = main ? null : await control('binding');
  let identity;
  const old = await question(view, before, '按顺序编号：红茶、咖啡', '1. 红茶\n2. 咖啡');
  const cancelled = await probe('cancel', async () => {
    const { dialog } = await preview(view, before);
    if (!main) {
      await probe('preview', () => verifyScope(dialog));
      identity = await profile(page);
    }
    await button(dialog, '取消').click();
    await dialog.waitFor({ state: 'hidden' });
    await openTargetChat(page, name);
    await preserved(page, old);
    assert.equal(calls.filter(c => c.method === 'agent.reset').length, 0);
    const after = await state(control, name);
    assert.deepEqual(configuration(after), configuration(before));
    assert.equal(after.cwd, before.cwd);
    assert.deepEqual(await control('cell'), cell);
    if (!main) {
      verifyBinding(binding, await control('binding'), before.agentId);
      assert.deepEqual(await control('grants'), grants);
      assert.equal(await control('files'), true);
    }
    await question(view, before, '反过来', '1. 咖啡\n2. 红茶', false);
  });
  const after = await step('action', async () => {
    const { dialog, operationId } = await preview(view, before);
    const since = calls.length;
    await button(dialog, '重置').click();
    const { params, result } = await receipt(calls, 'agent.reset', since);
    assert.deepEqual(params, { operationId });
    assert.equal(result.reset, true);
    assert.equal(result.actor, before.uri);
    assert.equal(result.agent, name);
    await dialog.waitFor({ state: 'hidden' });
    assert.equal(calls.filter(c => c.method === 'agent.reset').length, 1);
    const row = await state(control, name);
    assert.equal(row.agentId, before.agentId);
    return row;
  });
  await probe('history', async () => {
    const since = calls.length;
    await page.reload({ waitUntil: 'domcontentloaded' });
    await openTargetChat(page, name);
    await waitFor(() => calls.slice(since).some(c => c.method === 'conversations.history' &&
      c.params.conversationId === old.documentId && c.answer?.ok), 'reloaded conversation');
    const history = calls.slice(since).filter(c => c.method === 'conversations.history' &&
      c.params.conversationId === old.documentId && c.answer?.ok).flatMap(c => c.answer.result.entries);
    verifyHistory(old, history, await ids(page));
  });
  if (main) {
    await probe('configuration', async () => {
      assert.equal(after.model, null);
      assert.equal(after.provider, null);
      assert.notEqual(after.cwd, before.cwd);
      assert.ok(!after.cwd || after.cwd === info.defaultWorkspace);
      assert.equal(after.main, true);
    });
    await probe('access', async () => assert.deepEqual(await verifyAccess(control), access));
    const setup = await probe('setup', async () => {
      await reconfigure(page, name);
      await waitFor(async () => running(await state(control, name)), 'main ready');
    });
    await probe('recovery', async () => assert.ok(cancelled && setup));
    if (!setup) {
      combine('outcome', 'history', 'configuration', 'access', 'context');
      return;
    }
  } else {
    const current = await control('cell');
    await probe('identity', async () => {
      assert.equal(after.actor, before.actor);
      assert.equal(after.displayName, before.displayName);
      assert.equal(after.uri, before.uri);
      assert.equal(cell.params.responsibility, '核对资料');
      assert.equal(current.params.responsibility, cell.params.responsibility);
      await panel(page, name);
      assert.deepEqual(await profile(page), identity);
      assert.equal(calls.filter(c => c.method === 'agent.create').length, 0);
    });
    await probe('tools', async () => {
      assert.ok(cell.members.length > 0);
      assert.deepEqual(current.members, cell.members);
      assert.deepEqual(current.params, cell.params);
    });
    await probe('grants', async () => {
      assert.ok(grants.some(g => g.grantId === 'local-product'));
      assert.deepEqual(await control('grants'), grants);
    });
    await probe('files', async () => assert.equal(await control('files'), true));
    await probe('configuration', async () => {
      assert.ok(before.model);
      verifyBinding(binding, await control('binding'), before.agentId);
      assert.deepEqual(configuration(after), configuration(before));
    });
    await probe('directory', async () => {
      assert.equal(before.cwd, info.workspace);
      assert.equal(after.cwd, info.workspace);
    });
  }
  await probe('context', async () => {
    const reply = await question(view, after, '反过来', '请提供两件物品');
    assert.notEqual(reply.id, old.id);
  });
  combine('outcome', 'history', 'context', 'configuration', main ? 'access' : 'directory');
}

async function isolation({ probe }, { control, info, views: [owner, member] }) {
  const other = (await control('other')).find(row => row.actor === 'Review');
  const privateChat = await question(member, other);
  const orgs = await control('org');
  await group(member, info);
  await group(owner, info);
  const { result } = await submit(member, token(), 'conversations.post');
  await bubble(owner.page, result.messageId).waitFor({ timeout: 45_000 });
  const target = await state(control, 'Code');
  const { dialog, operationId } = await preview(owner, target);
  const since = owner.calls.length;
  await button(dialog, '重置').click();
  const reset = await receipt(owner.calls, 'agent.reset', since);
  assert.equal(reset.params.operationId, operationId);
  assert.equal(reset.result.actor, target.uri);
  await dialog.waitFor({ state: 'hidden' });
  await probe('org', async () => {
    assert.ok(orgs.some(row => row.listed));
    assert.deepEqual(await control('org'), orgs);
  });
  await member.page.reload();
  await owner.page.reload();
  await probe('group', async () => {
    await group(member, info);
    await group(owner, info);
    await bubble(member.page, result.messageId).waitFor();
    await bubble(owner.page, result.messageId).waitFor();
    const follow = await submit(owner, token(), 'conversations.post');
    assert.equal(follow.params.conversationId, info.group);
    await bubble(member.page, follow.result.messageId).waitFor({ timeout: 45_000 });
  });
  await probe('other-account', async () => {
    const row = (await control('other')).find(item => item.agentId === other.agentId);
    assert.deepEqual(configuration(row), configuration(other));
    await openTargetChat(member.page, other.actor);
    await preserved(member.page, privateChat);
    const next = await question(member, row, undefined, undefined, false);
    assert.equal(next.chat, privateChat.chat);
  });
}

async function platform({ control, views: [view] }) {
  const before = await control('cell');
  const target = await state(control, 'Code');
  assert.ok(before.members.some(row => row.role === 'adapter' && row.ref === 'e2e007-fake-lark-1'));
  const { dialog, operationId } = await preview(view, target);
  const since = view.calls.length;
  await button(dialog, '重置').click();
  const reset = await receipt(view.calls, 'agent.reset', since);
  assert.equal(reset.params.operationId, operationId);
  assert.equal(reset.result.actor, target.uri);
  await dialog.waitFor({ state: 'hidden' });
  await view.page.reload();
  await panel(view.page, 'Code');
  const after = await control('cell');
  assert.equal(after.cellId, before.cellId);
  assert.deepEqual(after.members, before.members);
  assert.deepEqual(after.params['cell.members'], before.params['cell.members']);
  assert.deepEqual(after.params['cell.connections'], before.params['cell.connections']);
}

async function unknown({ control, views: [view] }) {
  const old = await state(control, 'Code');
  const prior = await question(view, old);
  const { dialog, operationId } = await preview(view, old);
  const confirm = button(dialog, '重置');
  const result = await lostResponse(view, 'agent.reset', () => confirm.dblclick(), async () => {
    assert.equal(await view.page.getByText('已重置 Code').count(), 0);
    assert.ok(!await confirm.isEnabled());
  }, row => row.agentId === old.agentId && row.uri === old.uri);
  assert.ok(result.reset && result.actor === old.uri);
  assert.equal((await state(control, 'Code')).agentId, old.agentId);
  const since = view.calls.length;
  await openTargetChat(view.page, old.actor);
  const history = () => view.calls.slice(since).filter(c => c.method === 'conversations.history' &&
    c.params.conversationId === prior.documentId && c.answer?.ok);
  await waitFor(() => history().length > 0, 'history after reset');
  verifyHistory(prior, history().flatMap(c => c.answer.result.entries), await ids(view.page));
  const writes = view.calls.filter(c => c.method === 'agent.reset');
  assert.equal(writes.length, 1);
  assert.deepEqual(writes[0].params, { operationId });
}

export async function resetWorker(evidence) {
  try {
    await fixture('profile', data => reset(evidence, data, false));
  } finally {
    await evidence.probe('unknown', () => fixture('worker', unknown));
    evidence.combine('recovery', 'cancel', 'unknown');
    await evidence.probe('platform', () => fixture('platform', platform));
    await fixture('scope', data => isolation(evidence, data));
  }
}
