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
