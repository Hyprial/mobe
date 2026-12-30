import assert from 'node:assert/strict';
import { waitFor } from '../support/home.mjs';
import { button } from './support/chat.mjs';
import { panel } from './support/agents.mjs';
import { fixtureFor } from './support/runtime.mjs';

export const { fixture } = fixtureFor('3179', ['agent.cell.update', 'agent.model.configure', 'agent.start']);

export async function edit(page, tab) {
  await panel(page, 'Code');
  await button(page, '编辑资料').click();
  const region = page.getByRole('region', { name: '编辑 Code', exact: true });
  await region.getByRole('tab', { name: tab, exact: true }).click();
  return region;
}

export async function publish(page, control) {
  const before = await control('cell');
  await button(page, '检查并发布').click();
  await button(page, '发布').click();
  await waitFor(async () => (await control('cell')).revision > before.revision, 'persisted cell');
  const after = await control('cell');
  assert.equal(after.cellId, before.cellId);
  assert.equal(after.revision, before.revision + 1);
  return after;
}

export function verifyEdge(cell, from, on, to) {
  const edges = cell.params['cell.connections'];
  assert.ok(from && to && from !== to);
  assert.equal(edges?.length, 1);
  assert.equal(edges[0].from, from);
  assert.equal(edges[0].to, to);
  assert.equal(edges[0].on, on);
}

export function verifyRejectedEdge(before, after, answer) {
  assert.equal(answer?.ok, false);
  assert.equal(answer.code, 'INVALID_ARGUMENT');
  assert.ok(Number.isInteger(before.revision));
  assert.equal(after.revision, before.revision);
  assert.deepEqual(after, before);
}

export function verifyStaleModel(before, current, calls) {
  assert.equal(current.agentId, before.agentId);
  assert.equal(current.member, before.member);
  assert.equal(current.cell.revision, before.cell.revision + 1);
  assert.equal(current.binding, null);
  assert.deepEqual(calls.filter(c => ['agent.cell.update', 'agent.model.configure'].includes(c.method)), []);
}

export async function duplicateDraft(page, dialog, add) {
  for (let index = 0; index < 2; index++) {
    if (index) await add.click();
    await dialog.getByRole('combobox', { name: '什么时候' }).click();
    await page.getByRole('option', { name: '需要帮助时问', exact: true }).click();
    await button(dialog, '完成').click();
  }
}

export function verifyDuplicate(request, from, to) {
  const edges = request.params['cell.connections'];
  assert.equal(edges.length, 2);
  assert.deepEqual(edges[0], edges[1]);
  assert.deepEqual([edges[0].from, edges[0].on, edges[0].to], [from, 'ask', to]);
}

export async function pickPi(page, dialog) {
  await dialog.getByRole('combobox', { name: 'harness', exact: true }).click();
  await page.getByRole('option', { name: 'Pi', exact: true }).click();
  await button(dialog, '选择模型').click();
}
