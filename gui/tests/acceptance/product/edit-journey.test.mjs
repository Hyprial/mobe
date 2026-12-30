// @vitest-environment node
import { it, expect } from 'vitest';
import { verifyEdge, verifyRejectedEdge, verifyStaleModel } from './edit-journey.mjs';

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
