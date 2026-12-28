import assert from 'node:assert/strict';
import { chatPage, openContacts, openTargetChat } from '../../support/browser.mjs';
import { waitFor } from '../../support/home.mjs';
import { bubble, button, ids, input, messages, submit, token } from './chat.mjs';

export function verifyStart(params, result, id, cwd) {
  assert.ok(id);
  assert.equal(params.name, id);
  assert.equal(params.harness, 'pi');
  if (cwd) assert.equal(params.cwd, cwd);
  assert.equal(result.accepted, true);
  assert.equal(result.running, true);
}

export function verifyHistory(old, history, visible) {
  const prior = [old.id, old.sent];
  assert.ok(!history.some(e => prior.includes(e.messageId) || /红茶|咖啡/.test(e.message)));
  assert.ok(!visible.some(id => prior.includes(id)));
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
  return { id, sent: result.messageId, chat: result.conversationId, documentId: record.params.conversationId, expected };
}

export async function preserved(page, old) {
  await bubble(page, old.sent).waitFor();
  await bubble(page, old.id).waitFor();
  assert.equal((await bubble(page, old.id).innerText()).trim(), old.expected);
}

export async function lostResponse(view, method, click, verifyPending, matches) {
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
  await waitFor(() => reconciled(calls, failedAt, matches), 'readback of target');
  assert.equal(calls.slice(since).filter(c => c.method === method).length, 1);
  return received.result;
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
