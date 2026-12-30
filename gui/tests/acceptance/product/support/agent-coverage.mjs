import assert from 'node:assert/strict';
import { openFromPlus } from '../../support/browser.mjs';
import { waitFor } from '../../support/home.mjs';
import { panel } from './agents.mjs';
import { button } from './chat.mjs';
import { fixtureFor, Unavailable } from './runtime.mjs';

export const { fixture, connect } = fixtureFor('3330', [
  'agent.create', 'agent.start', 'agent.cell.update', 'agent.destroy.preview', 'agent.destroy',
  'message.send', 'conversations.history', 'conversations.create', 'conversations.list',
  'user.provider.setEnabled', 'user.provider.models',
  'agent.rename', 'agent.model.configure', 'conversations.post', 'agent.list',
]);
export const field = (region, name) => region.getByRole('textbox', { name, exact: true });
export const tab = (region, name) => region.getByRole('tab', { name, exact: true }).click();
export const writes = (view, method, start = 0) => view.calls.slice(start).filter(c => c.method === method);

export async function available(item) {
  if (!await item.isVisible()) throw new Unavailable();
  return item;
}

export async function edit(page) {
  await panel(page, 'Code');
  await button(page, '编辑资料').click();
  const form = page.getByRole('region', { name: '编辑 Code', exact: true });
  await form.waitFor();
  return form;
}

export async function create(page, name) {
  await openFromPlus(page, '创建 Agent', 'agent-create');
  const form = page.getByRole('region', { name: '创建 Agent', exact: true });
  await field(form, '名字').fill(name);
  await field(form, '职责').fill('核对资料');
  await tab(form, '运行');
  return form;
}

export async function publish(form, control, before) {
  await button(form, '检查并发布').click();
  await button(form, '发布').click();
  await waitFor(async () => (await control('cell')).revision > before.revision, 'published revision');
  const after = await control('cell');
  assert.equal(after.revision, before.revision + 1);
  assert.ok(before.cellId);
  assert.equal(after.cellId, before.cellId);
  return after;
}

export function verifyChoice({ params, result }, status, cell, id, model) {
  const members = cell.members.filter(m => m.role === 'harness').map(m => m.ref);
  const entry = cell.params['cell.entry'] ?? (members.length === 1 ? members[0] : null);
  assert.ok(id && entry && members.includes(entry));
  assert.equal(params.name, id);
  assert.equal(params.member, entry);
  assert.equal(params.configuration.model, model);
  assert.equal(cell.params['cell.members']?.[entry]?.model, model);
  for (const read of [result, status]) {
    assert.equal(read.agentId, id);
    assert.equal(read.member, entry);
    assert.equal(read.cell.revision, cell.revision);
    assert.equal(read.cell.intentMatches, true);
    assert.ok(read.binding?.bindingRef && read.binding.bindingRevision > 0);
    assert.equal(read.binding.configuration.harness, 'pi');
    assert.equal(read.binding.configuration.model, model);
  }
  assert.deepEqual(result.binding, status.binding);
}

export function verifyRename({ params, result }, saved, id, name) {
  assert.ok(id && name);
  assert.equal(params.name, id);
  assert.equal(params.displayName, name);
  for (const row of [result.agent, saved]) {
    assert.equal(row.agentId, id);
    assert.equal(row.displayName, name);
  }
}

export function verifyNoResend(calls) {
  assert.deepEqual(calls.filter(c => c.method === 'message.send' || c.method === 'conversations.post'), []);
}

export function verifyRemoval(before, after, lead) {
  const refs = cell => cell.members.filter(member => member.role === 'harness').map(member => member.ref);
  assert.deepEqual(refs(before), [lead, 'review', 'backup']);
  assert.equal(before.params['cell.entry'], lead);
  assert.ok(before.params['cell.connections'].some(edge => edge.from === lead && edge.to === 'review'));
  assert.deepEqual(refs(after), ['review', 'backup']);
  assert.equal(after.params['cell.entry'], 'review');
  assert.equal(after.params['cell.members']?.[lead], undefined);
  assert.deepEqual(after.params['cell.connections'] ?? [], []);
}

export function verifyRetry(records, id) {
  const creates = records.filter(r => r.method === 'agent.create');
  assert.ok(creates[0]?.answer?.result?.created);
  const starts = records.filter(r => r.method === 'agent.start');
  assert.ok(id);
  assert.deepEqual(creates.map(r => r.answer.result.agent.agentId), [id]);
  assert.deepEqual(starts.map(r => r.params.name), [id, id]);
  assert.ok(records.indexOf(creates[0]) < records.indexOf(starts[0]));
  assert.equal(starts[0].answer.ok, false);
  assert.equal(starts[0].answer.code, 'HARNESS_CWD_MISSING');
  assert.equal(starts[1].answer.ok, true);
  assert.equal(starts[1].answer.result.running, true);
}

export function completeDirectory(calls) {
  const reads = calls.filter(c => c.method === 'conversations.list' &&
    (!c.params.kinds || ['direct', 'group'].every(kind => c.params.kinds.includes(kind))));
  const start = reads.findLastIndex(c => !c.params.cursor);
  if (start < 0) return;
  const rows = [];
  const seen = new Set();
  let cursor;
  for (const { params, answer } of reads.slice(start)) {
    if ((params.cursor ?? undefined) !== cursor || seen.has(cursor)) return;
    seen.add(cursor);
    const page = answer?.result;
    if (!answer?.ok || !page?.ok || !page.recordAvailable || !Array.isArray(page.conversations)) return;
    rows.push(...page.conversations);
    if (page.nextCursor === null) return rows;
    if (!page.nextCursor) return;
    cursor = page.nextCursor;
  }
}

export function verifyDeletedChats(rows, chats, group) {
  assert.ok(rows.some(head => head.conversationId === group));
  for (const { documentId, chat } of chats) {
    assert.ok(documentId && chat);
    assert.ok(!rows.some(head => head.conversationId === documentId || head.legacyConversationId === chat));
  }
}

export function verifyLastMember(before, after, attempts) {
  assert.deepEqual(after, before);
  assert.deepEqual(after.members.filter(m => m.role === 'harness').map(m => m.ref), ['review']);
  if (!attempts.length) return;
  assert.equal(attempts.length, 1);
  const [{ params, answer }] = attempts;
  assert.equal(params.expectedRevision, before.revision);
  assert.ok(!params.members.some(m => m.role === 'harness'));
  assert.equal(answer.ok, false);
  assert.equal(answer.code, 'INVALID_ARGUMENT');
}

export function verifyCorrection(before, after, prior, current, text) {
  assert.equal(after.cellId, before.cellId);
  assert.equal(after.revision, before.revision + 1);
  assert.equal(after.params.responsibility, text);
  assert.deepEqual(after.members, before.members);
  assert.deepEqual(after.params['cell.connections'] ?? [], before.params['cell.connections'] ?? []);
  assert.equal(current.agentId, prior.agentId);
  assert.equal(current.member, prior.member);
  assert.deepEqual(current.binding, prior.binding);
}

export function keyForLabel(keys, label) {
  const matches = keys.filter(({ keyId }) => keyId && (keyId === label ||
    (keyId.length > 8 && keyId.slice(0, 3) + '…' + keyId.slice(-4) === label)));
  if (matches.length !== 1) throw new Unavailable();
  return matches[0].keyId;
}

export function disabledOutcome(calls, target) {
  const { documentId, chat, sent, agentId } = target;
  if (!documentId || !chat || !sent || !agentId) return;
  let failure;
  for (const { method, params, answer } of calls) {
    if (method !== 'conversations.history' || params.conversationId !== documentId || !answer?.ok) continue;
    const result = answer.result;
    if (!result?.ok || result.conversationId !== documentId || result.legacyConversationId !== chat) continue;
    for (const row of result.entries) {
      if (row.replyTo?.messageId === sent) return;
      if (row.messageId !== sent || row.to !== agentId || row.conversationId !== documentId) continue;
      failure = result.recordAvailable && result.pageCompleteness === 'complete' && result.nextCursor === null &&
        row.executionFailure?.reason === 'provider-disabled' ? row.executionFailure : undefined;
    }
  }
  return failure;
}
