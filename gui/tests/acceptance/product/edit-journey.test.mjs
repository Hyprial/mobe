// @vitest-environment node
import { it, expect } from 'vitest';
import { verifyEdge } from './edit-journey.mjs';

const edge = { from: 'code', on: 'done', to: 'review' };
const cell = (...rows) => ({ params: { 'cell.connections': rows } });
it('requires exactly one persisted connection', () => {
  verifyEdge(cell(edge), 'code', 'done', 'review');
  for (const other of [cell(), cell(edge, edge), cell({ ...edge, on: 'ask' }),
    cell({ ...edge, to: 'code' }), cell({ ...edge, from: 'other' })]) {
    expect(() => verifyEdge(other, 'code', 'done', 'review')).toThrow();
  }
});
