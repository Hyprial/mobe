import assert from 'node:assert/strict';
import { openTargetChat } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { completeDirectory, edit, fixture, verifyDeletedChats, waitEvidence, writes } from './support/agent-coverage.mjs';
import { panel, question, state } from './support/agents.mjs';
import { button, input, submit, token } from './support/chat.mjs';
import { receipt, run, Unavailable } from './support/runtime.mjs';

await run({
  'F17.08': ({ step, probe }) => fixture('delete', async ({ info, views: [view], control }) => {
    const { page, calls } = view;
    const agent = await state(control, 'Code');
    const main = await state(control, info.main);
    assert.ok(!agent.main && agent.agentId !== main.agentId);
    const roster = await control('roster');
    assert.ok(roster.includes(agent.agentId));
    const dialog = page.getByRole('dialog', { name: '删除 Code', exact: true });
    const confirm = button(dialog, '删除 Agent');
    const preview = async () => {
      const form = await edit(page);
      const since = calls.length;
      await button(form, '删除 Agent').click();
      await dialog.waitFor();
      assert.match(await dialog.innerText(), /删除 Code/);
      await waitFor(() => writes(view, 'agent.destroy.preview', since)[0]?.answer, 'preview');
      const [call] = writes(view, 'agent.destroy.preview', since);
      assert.ok([agent.agentId, agent.uri, agent.actor].filter(Boolean).includes(call.params.name));
      return call.answer;
    };
    const chats = await step('action', async () => {
      await panel(page, info.main);
      assert.equal(await button(page, '删除 Agent').count(), 0);
      const first = await question(view, agent);
      await button(page, '与 Code 新建对话').click();
      const second = await question(view, agent, token(), undefined, false);
      assert.notEqual(first.documentId, second.documentId);
      assert.notEqual(first.chat, second.chat);
      return [first, second];
    });
    await step('cancel', async () => {
      const answer = await preview();
      assert.ok(answer.ok && answer.result.operationId);
      await button(dialog, '取消').click();
      await dialog.waitFor({ state: 'hidden' });
      assert.equal(writes(view, 'agent.destroy').length, 0);
      assert.deepEqual(await control('roster'), roster);
      assert.equal((await state(control, 'Code')).agentId, agent.agentId);
      const since = calls.length;
      await page.reload();
      const list = () => completeDirectory(calls.slice(since), 'user:' + info.uidA);
      await waitEvidence(list, 'complete directory after cancellation');
      for (const chat of chats) {
        assert.ok(list().some(head => head.conversationId === chat.documentId && head.legacyConversationId === chat.chat));
        const history = await control('history:' + chat.documentId);
        assert.equal(history.conversationId, chat.documentId);
        assert.equal(history.legacyConversationId, chat.chat);
        if (history.recordAvailable !== true || history.pageCompleteness !== 'complete' ||
            history.nextCursor !== null || history.nextOlderCursor != null) throw new Unavailable();
        for (const id of [chat.sent, chat.id]) {
          const row = history.entries.find(entry => entry.messageId === id);
          assert.equal(row?.message.trim(), chat.expected);
        }
      }
      assert.equal(writes(view, 'agent.destroy').length, 0);
    });
    const checkWaiting = async () => {
      const waiting = await state(control, 'Code');
      if (waiting.runState?.reason !== 'permission-wait') throw new Unavailable();
      assert.equal(waiting.agentId, agent.agentId);
      assert.equal(waiting.runState.state, 'blocked');
      await page.reload();
      const answer = await preview();
      assert.equal(answer.ok, false);
      await dialog.getByRole('alert').filter({ hasText: /任务|权限|确认/ }).waitFor();
      assert.ok(!await confirm.isVisible() || await confirm.isDisabled());
      assert.equal(writes(view, 'agent.destroy').length, 0);
      assert.equal((await state(control, 'Code')).runState.reason, 'permission-wait');
    };
    await probe('busy', async () => {
      await page.reload();
      await openTargetChat(page, 'Code');
      await input(page).waitFor();
      await control('hold');
      try {
        await submit(view, token());
        await waitFor(() => control('busy'), 'in-flight model call', 45_000);
        const answer = await preview();
        assert.equal(answer.ok, false);
        await dialog.getByRole('alert').filter({ hasText: /任务|执行|忙|确认/ }).waitFor();
        assert.ok(!await confirm.isVisible() || await confirm.isDisabled());
        assert.equal(writes(view, 'agent.destroy').length, 0);
      } finally {
        await control('release');
        await waitFor(async () => {
          const run = (await state(control, 'Code')).runState;
          return run?.baseState === 'idle' || run?.reason === 'permission-wait';
        }, 'idle or waiting for permission', 60_000);
      }
    });
    await probe('waiting', checkWaiting);
    await step('recovery', async () => {
      if ((await state(control, 'Code')).runState?.baseState !== 'idle') throw new Unavailable();
      await page.reload();
      const answer = await preview();
      assert.ok(answer.ok && answer.result.operationId);
      await dialog.getByText(answer.result.workspace.path, { exact: true }).waitFor();
      assert.equal((await state(control, 'Code')).agentId, agent.agentId);
      await confirm.click();
      const { params } = await receipt(calls, 'agent.destroy');
      assert.equal(params.operationId, answer.result.operationId);
    });
    await step('outcome', async () => {
      await waitFor(async () => !(await control('state')).some(row => row.agentId === agent.agentId), 'agent removed');
      assert.equal((await state(control, info.main)).agentId, main.agentId);
      assert.equal(writes(view, 'agent.destroy').length, 1);
    });
    await probe('conversations', async () => {
      const since = calls.length;
      await page.reload();
      const list = () => completeDirectory(calls.slice(since), 'user:' + info.uidA);
      await waitEvidence(list, 'complete directory after deletion');
      verifyDeletedChats(list(), chats, info.group);
      const recent = page.getByRole('navigation', { name: '最近对话' });
      await recent.getByText('每周同步', { exact: true }).first().waitFor();
      assert.equal(await recent.getByText('Code', { exact: true }).count(), 0);
    });
    await step('roster', async () => {
      assert.deepEqual(await control('roster'), roster.filter(id => id !== agent.agentId));
    });
  }),
});
