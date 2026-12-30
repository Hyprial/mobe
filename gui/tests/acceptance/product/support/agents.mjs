import assert from 'node:assert/strict';
import { chatPage, openContacts, openTargetChat } from '../../support/browser.mjs';
import { waitFor } from '../../support/home.mjs';
import { bubble, button, ids, input, messages, submit, token } from './chat.mjs';
import { receipt } from './runtime.mjs';

export function verifyStart(params, result, id, cwd) {
  assert.ok(id);
  assert.equal(params.name, id);
  assert.equal(params.harness, 'pi');
  if (cwd) assert.equal(params.cwd, cwd);
  assert.equal(result.accepted, true);
  assert.equal(result.running, true);
}

function completeHistory(old, calls) {
  let complete = false;
  for (const { params, answer } of calls) {
    const page = answer?.result;
    if (!answer?.ok || page?.ok !== true || page.conversationId !== old.documentId ||
        page.mode !== params.mode || page.recordAvailable !== true || page.pageCompleteness !== 'complete' ||
        !Array.isArray(page.entries) || (page.legacyConversationId !== old.chat &&
          !(page.legacyConversationId === null && !page.entries.length))) {
      complete = false;
    } else if (params.mode === 'after') {
      complete = complete && page.nextCursor === null && page.nextOlderCursor == null;
    } else {
      const whole = params.mode === undefined && page.nextOlderCursor == null;
      const tail = params.mode === 'tail' && page.nextOlderCursor === null;
      complete = params.cursor === undefined && page.nextCursor === null && (whole || tail);
    }
  }
  return complete;
}

function reads(old, calls) {
  return calls.filter(c => c.method === 'conversations.history' && c.params.conversationId === old.documentId);
}

export function verifyHistory(old, calls, visible, second) {
  const history = reads(old, calls);
  assert.ok(old.documentId && old.chat && completeHistory(old, history));
  const prior = [old.id, old.sent];
  if (second) {
    assert.equal(second.documentId, old.documentId);
    assert.equal(second.chat, old.chat);
    prior.push(second.id, second.sent);
  }
  assert.ok(prior.every(Boolean) && new Set(prior).size === prior.length);
  const entries = history.flatMap(c => c.answer?.ok ? c.answer.result.entries : []);
  assert.ok(!entries.some(e => prior.includes(e.messageId) || /红茶|咖啡/.test(e.message)));
  assert.ok(!visible.some(id => prior.includes(id)));
}

export async function checkResetHistory({ page, calls }, since, old, second) {
  await waitFor(() => completeHistory(old, reads(old, calls.slice(since))), 'complete original conversation');
  const visible = await ids(page);
  verifyHistory(old, calls.slice(since), visible, second);
}

export function verifyBinding(before, after, id) {
  assert.equal(before.agentId, id);
  assert.ok(before.member && before.binding?.bindingRef && before.binding.bindingRevision > 0);
  assert.ok(before.binding.configuration.model && before.binding.configuration.harness === 'pi');
  assert.equal(before.cell.intentMatches, true);
  assert.equal(after.agentId, id);
  assert.equal(after.member, before.member);
  assert.equal(after.cell.intentMatches, true);
  assert.deepEqual(after.binding, before.binding);
}

export function verifyCreated(original, pending, writes, current, duty, folder) {
  const keys = rows => rows.map(row => row.agentId).sort();
  assert.deepEqual(keys(original), keys(pending));
  assert.equal(writes.length, 1);
  const [call] = writes;
  assert.equal(call.method, 'agent.create');
  assert.equal(call.params.name, 'Notes');
  assert.ok(call.answer.ok && call.answer.result.created);
  const agent = call.answer.result.agent;
  assert.ok(agent.agentId && !keys(original).includes(agent.agentId));
  assert.equal(agent.actor, 'Notes');
  assert.deepEqual(keys(current), [...keys(original), agent.agentId].sort());
  const notes = current.filter(row => row.actor === 'Notes');
  assert.equal(notes.length, 1);
  assert.equal(notes[0].agentId, agent.agentId);
  assert.equal(notes[0].cwd, folder);
  assert.equal(duty, '核对资料');
}

export async function reviewPlan({ page, calls }, { dialog, answer }, { control, original, since, folder }, cancel) {
  const writes = (end = calls.length) => calls.slice(since, end).filter(c => c.method === 'agent.create');
  const unchanged = async () => {
    const rows = await control('state');
    assert.deepEqual(rows.map(a => a.agentId).sort(), original.map(a => a.agentId).sort());
    assert.equal(writes().length, 0, 'creation before confirmation');
    return rows;
  };
  let plan;
  await waitFor(async () => {
    for (const candidate of [dialog, answer]) {
      const confirm = button(candidate, '确认创建');
      if (await confirm.isVisible() && await confirm.isEnabled()) {
        plan = candidate;
        return true;
      }
    }
    return false;
  }, 'usable creation proposal', 60_000);
  const text = await plan.innerText();
  assert.ok(text.includes('Notes') && text.includes('核对资料') && text.includes(folder));
  const pending = await unchanged();
  const confirm = button(plan, '确认创建');
  const closed = () => (plan === dialog ? dialog : confirm).waitFor({ state: 'hidden' });
  if (cancel) {
    await button(plan, '取消').click();
    await closed();
    await unchanged();
    return;
  }
  const mark = token();
  let clickedAt;
  await page.exposeFunction(mark, () => { clickedAt = calls.length; });
  await confirm.evaluate((node, key) => {
    node.addEventListener('click', event => {
      if (event.isTrusted) void window[key]();
    }, { once: true, capture: true });
  }, mark);
  await confirm.click();
  await waitFor(() => clickedAt !== undefined, 'confirmation click');
  assert.equal(writes(clickedAt).length, 0, 'creation before confirmation');
  await receipt(calls, 'agent.create', clickedAt);
  if (plan === dialog) await closed();
  const duty = await control('duty');
  const current = await control('state');
  verifyCreated(original, pending, writes(), current, duty, folder);
}

export function reconciled(calls, failedAt, matches) {
  return Number.isInteger(failedAt) && calls.slice(failedAt).some(c => c.method === 'agent.list' &&
    c.answer?.ok && c.answer.result.agents.some(matches));
}

export async function addHarness(page, existing = false) {
  if (existing) await page.getByText('默认 harness', { exact: true }).click();
  else await page.getByRole('button', { name: /添加 harness/ }).click();
  const dialog = page.getByRole('dialog').last();
  const choice = dialog.getByRole('combobox', { name: 'harness', exact: true });
  await choice.click();
  await page.getByRole('option', { name: 'Pi', exact: true }).click();
  await button(dialog, '选择模型').click();
  const model = page.getByRole('button', { name: /mobe-e2e-local.*e2e-model/ });
  const consent = button(page, '允许并读取模型');
  await consent.or(model).first().waitFor();
  if (await consent.isVisible()) await consent.click();
  await model.click();
  await button(dialog, '完成').click();
}

export const toggle = page => page.getByRole('switch', { name: '启用', exact: true });
export async function panel(page, name) {
  await openContacts(page);
  await page.locator('[data-contacts-group="agents"]').getByText(name, { exact: true }).click();
  await toggle(page).waitFor();
}

export async function state(control, name) {
  const found = (await control('state')).filter(a => a.actor === name);
  assert.equal(found.length, 1);
  assert.ok(found[0].agentId);
  return found[0];
}

export function running(row) {
  return ['idle', 'in-turn'].includes(row.runState?.baseState) &&
    ['current', 'partial'].includes(row.runState.observationHealth);
}

export function stopped(row) {
  return row.runState?.baseState === 'not-running' ||
    (row.status === 'offline' && row.harness === null && !row.startupFailure);
}

export async function question(view, agent, text = token(), expected = text, open = true) {
  const { page, calls } = view;
  if (open) await openTargetChat(page, agent.actor);
  await chatPage(page).getByRole('heading', { name: agent.actor, exact: true }).waitFor();
  await input(page).waitFor();
  const old = await ids(page);
  const since = calls.length;
  const { result, params } = await submit(view, text);
  assert.ok([agent.agentId, agent.uri, agent.actor].includes(params.to?.[0]));
  const answer = messages(page).and(page.locator('[data-author="other"]')).filter({ hasText: expected });
  let id;
  await waitFor(async () => {
    const matches = await answer.evaluateAll(list => list.map(row => row.dataset.messageId));
    id = matches.find(value => value && !old.includes(value));
    return id;
  }, 'new answer', 60_000);
  assert.equal((await bubble(page, id).innerText()).trim(), expected);
  const history = () => calls.slice(since).find(c => c.method === 'conversations.history' && c.answer?.ok &&
    c.answer.result.entries.some(e => e.messageId === id) &&
    c.answer.result.entries.some(e => e.messageId === result.messageId));
  await waitFor(history, 'linked private history');
  const record = history();
  const row = record.answer.result.entries.find(entry => entry.messageId === id);
  assert.ok([agent.agentId, agent.uri, agent.actor].includes(row.from));
  if (row.replyTo) assert.equal(row.replyTo.messageId, result.messageId);
  assert.ok(record.params.conversationId && result.conversationId);
  assert.equal(record.answer.result.conversationId, record.params.conversationId);
  assert.equal(record.answer.result.legacyConversationId, result.conversationId);
  return { id, sent: result.messageId, chat: result.conversationId, documentId: record.params.conversationId, expected };
}

export async function preserved(page, old) {
  await bubble(page, old.sent).waitFor();
  await bubble(page, old.id).waitFor();
  assert.equal((await bubble(page, old.id).innerText()).trim(), old.expected);
}

export async function lostResponse(view, method, click, verifyPending, matches, afterFailure) {
  const { page, calls } = view;
  const since = calls.length;
  const path = '**/daemon/request/' + method;
  let release;
  const hold = new Promise(resolve => { release = resolve; });
  let intercepted = false;
  let received;
  let dropped = false;
  let failedAt;
  let pendingError;
  await page.route(path, async route => {
    intercepted = true;
    await hold;
    try {
      received = await (await route.fetch({ maxRetries: 0 })).json();
    } catch {
      received = null;
    } finally {
      const failed = request => {
        if (request === route.request()) failedAt = calls.length;
      };
      page.on('requestfailed', failed);
      try {
        await route.abort('failed');
        await waitFor(() => failedAt !== undefined, 'browser observed write failure');
      } catch (error) {
        pendingError ??= error;
      } finally {
        page.off('requestfailed', failed);
        dropped = true;
      }
    }
  }, { times: 1 });
  try {
    await click();
    await waitFor(() => intercepted, 'intercept write');
    await verifyPending();
  } catch (error) {
    pendingError = error;
  } finally {
    release();
  }
  if (intercepted) await waitFor(() => dropped, 'lost response', 45_000);
  if (pendingError) throw pendingError;
  assert.equal(received?.ok, true);
  await afterFailure?.();
  await waitFor(() => reconciled(calls, failedAt, matches), 'readback of target');
  assert.equal(calls.slice(since).filter(c => c.method === method).length, 1);
  return received.result;
}

export async function recoverReset(view, dialog, old, operationId, open = openTargetChat) {
  const confirm = button(dialog, '重置');
  const locked = async () => {
    assert.equal(await view.page.getByText('已重置 ' + old.actor).count(), 0);
    assert.equal(await confirm.isEnabled(), false);
  };
  let since;
  const result = await lostResponse(view, 'agent.reset', () => confirm.dblclick(), locked,
    row => row.agentId === old.agentId && row.uri === old.uri, async () => {
      const notice = dialog.getByRole('alert');
      await notice.waitFor();
      assert.match(await notice.innerText(), /结果未知.*核对/);
      await locked();
      await button(dialog, '取消').click();
      await dialog.waitFor({ state: 'hidden' });
      since = view.calls.length;
      await open(view.page, old.actor);
    });
  assert.ok(result.reset && result.actor === old.uri);
  const writes = view.calls.filter(c => c.method === 'agent.reset');
  assert.equal(writes.length, 1);
  assert.deepEqual(writes[0].params, { operationId });
  return since;
}

export async function command(page, name, alternative) {
  const more = button(page, '更多操作');
  if (await more.isVisible()) {
    await more.click();
    await page.getByRole('menuitem', { name, exact: true }).click();
  } else {
    await alternative.click();
  }
}
