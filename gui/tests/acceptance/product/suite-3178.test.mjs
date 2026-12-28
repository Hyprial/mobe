// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { checkJourneys } from './support/registration.mjs';
import { evaluate } from './support/runtime.mjs';
import { verifyReply } from './support/replies.mjs';

const cases = {
  'F07.03': [
    'direct',
    'no-refresh',
    'draft',
    'roundtrip',
    'roster',
    'add-member',
    'group-exchange'
  ],
  'G12': [
    'questions',
    'plain-text',
    'agent'
  ],
  'G13': [
    'questions',
    'fresh'
  ],
  'F28.02': [
    'questions',
    'member',
    'owner',
    'new-topic',
    'rejoin',
    'reverse-order',
    'membership-history'
  ]
};

describe('conversation journeys', () => {
  checkJourneys(cases);

  it('rejects stale, unrelated, impersonated and wrong-order group answers', () => {
    const expected = '1. 铅笔\n2. 松果';
    const row = { messageId: 'new', from: 'Code', replyTo: { messageId: 'q2' }, message: expected };
    const check = change => verifyReply({ ...row, ...change }, 'Code', 'q2', ['old'], expected);
    check({});
    for (const change of [{ messageId: 'old' }, { from: 'other' }, { replyTo: { messageId: 'q1' } },
      { message: '1. 松果\n2. 铅笔' }, { message: expected + ' 红茶' }]) {
      expect(() => check(change)).toThrow();
    }
  });

  it('keeps a failed live update red when reloading makes a reply possible', async () => {
    const cases = { direct: ['action', 'outcome', 'no-refresh', 'roundtrip', 'draft'] };
    const report = await evaluate({ cases }, {
      direct: async ({ step, probe, combine }) => {
        await step('action', () => true);
        await probe('no-refresh', () => { throw new Error('timeout'); });
        await step('roundtrip', () => true);
        combine('outcome', 'no-refresh', 'draft', 'roundtrip');
      },
    });
    expect(report.results.direct).toEqual({
      action: 'PASS', outcome: 'FAIL', 'no-refresh': 'FAIL', roundtrip: 'PASS', draft: 'BLOCKED',
    });
  });

});
