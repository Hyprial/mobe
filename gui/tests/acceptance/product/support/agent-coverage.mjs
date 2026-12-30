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
