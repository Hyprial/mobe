// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { evaluate } from './support/runtime.mjs';

describe('product test results', () => {
  it('keeps failures, dependent checks and independent journeys distinct', async () => {
    const keys = ['action', 'outcome', 'recovery'];
    const report = await evaluate({ cases: { one: keys, two: keys } }, {
      one: async ({ step }) => {
        await step('action', () => true);
        await step('outcome', () => { throw new Error('private'); });
      },
      two: async ({ step }) => {
        for (const key of keys) await step(key, () => true);
      },
    });
    expect(report.results).toEqual({
      one: { action: 'PASS', outcome: 'FAIL', recovery: 'BLOCKED' },
      two: { action: 'PASS', outcome: 'PASS', recovery: 'PASS' },
    });
  });

});
