// @vitest-environment node
import { it, expect } from 'vitest';
import { duplicateDraft, pickPi, verifyDuplicate, verifyEdge, verifyRejectedEdge, verifyStaleModel } from './edit-journey.mjs';

const edge = { from: 'code', on: 'done', to: 'review' };
const cell = (...rows) => ({ params: { 'cell.connections': rows } });
it('requires exactly one persisted connection', () => {
  verifyEdge(cell(edge), 'code', 'done', 'review');
  for (const other of [cell(), cell(edge, edge), cell({ ...edge, on: 'ask' }),
    cell({ ...edge, to: 'code' }), cell({ ...edge, from: 'other' })]) {
    expect(() => verifyEdge(other, 'code', 'done', 'review')).toThrow();
  }
});

it('requires a rejected duplicate write and the exact original revision and content', () => {
  const before = { ...cell(edge), revision: 5 };
  const reply = { ok: false, code: 'INVALID_ARGUMENT' };
  verifyRejectedEdge(before, structuredClone(before), reply);
  expect(() => verifyRejectedEdge(before, { ...before, revision: 6 }, reply)).toThrow();
  expect(() => verifyRejectedEdge(before, { ...before, params: {} }, reply)).toThrow();
  expect(() => verifyRejectedEdge(before, before, { ok: true })).toThrow();
});

it('keeps the same unbound model target after a conflicting revision', () => {
  const original = { agentId: 'one', member: 'primary', binding: null, cell: { revision: 2 } };
  const current = { ...original, cell: { revision: 3 } };
  verifyStaleModel(original, current, []);
  expect(() => verifyStaleModel(original, original, [])).toThrow();
  expect(() => verifyStaleModel(original, { ...current, member: 'other' }, [])).toThrow();
  expect(() => verifyStaleModel(original, current, [{ method: 'agent.model.configure' }])).toThrow();
});

it('changes the existing connection and adds the same new trigger so the review has a diff', async () => {
  const rows = [structuredClone(edge)];
  const dialog = { getByRole: () => ({ click: async () => {} }) };
  const page = { getByRole: (_, { name }) => ({ click: async () => {
    expect(name).toBe('需要帮助时问');
    rows.at(-1).on = 'ask';
  } }) };
  await duplicateDraft(page, dialog, { click: async () => rows.push(structuredClone(edge)) });
  expect(rows).toEqual([{ ...edge, on: 'ask' }, { ...edge, on: 'ask' }]);
  verifyDuplicate(cell(...rows), 'code', 'review');
  for (const invalid of [cell(edge, edge), cell(rows[0]), cell(rows[0], edge), cell(rows[0], { ...rows[1], route: 'x' })]) {
    expect(() => verifyDuplicate(invalid, 'code', 'review')).toThrow();
  }
});

it('chooses Pi before opening the model picker for an unbound member', async () => {
  const clicks = [];
  const page = { getByRole: (role, { name }) => ({ click: async () => clicks.push([role, name]) }) };
  await pickPi(page, page);
  expect(clicks).toEqual([['combobox', 'harness'], ['option', 'Pi'], ['button', '选择模型']]);
});
