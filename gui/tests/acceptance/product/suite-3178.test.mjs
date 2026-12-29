// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { checkJourneys } from './support/registration.mjs';
import { evaluate } from './support/runtime.mjs';
import { reselectAndCheck, verifyReply, verifyQuestion, verifyPlainText } from './support/replies.mjs';
import { attempt, verifyRoster, verifyDenial } from './support/revocation.mjs';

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

  it.each([
    [true, false, 'FAIL', 'PASS'],
    [true, true, 'FAIL', 'FAIL'],
    [false, true, 'PASS', 'FAIL'],
    [false, false, 'PASS', 'PASS'],
  ])('separates G12 timeout=%s from a late reply to plain text=%s', async (timeout, late, recovery, plain) => {
    const rows = [];
    let reads = 0;
    const check = () => {
      reads++;
      verifyPlainText('typed', [], rows);
    };
    const reselect = async () => {
      if (late) rows.push({ replyTo: { messageId: 'typed' } });
      if (timeout) throw new Error('linked answer timeout');
    };
    const report = await evaluate({ cases: { G12: ['plain-text', 'recovery'] } }, {
      G12: evidence => evidence.step('plain-text', () => reselectAndCheck(evidence, check, reselect)),
    });
    expect(report.results.G12).toEqual({ 'plain-text': plain, recovery });
    expect(reads).toBe(2);
  });

  const info = { nameA: 'owner', uidA: 'one', nameB: 'peer', uidB: 'two' };
  const owner = { user: 'user:owner', uidRef: 'one' };
  const peer = { user: 'user:peer' };
  const absent = { rows: 0, hints: 0, actions: 0 };
  const hint = { rows: 1, hints: 1, actions: 0 };
  const history = { directId: 'verified', group: ['g1'], direct: ['d1'] };
  const denial = { opened: true, refused: true, editable: false, sendable: false, writes: 0 };

  it.each([false, true])('opens the verified read-only conversation after removal (hint=%s)', async hinted => {
    const events = [];
    const hidden = { isVisible: async () => false };
    const old = {
      isVisible: async () => true, isEnabled: async () => true,
      click: async () => events.push('direct'),
    };
    const page = {
      getByRole: role => {
        expect(role).toBe('navigation');
        return { locator: selector => {
          expect(selector).toBe('[data-conversation-id="verified"]');
          return { getByRole: () => ({ first: () => old }) };
        } };
      },
      locator: () => ({
        getByRole: () => hidden,
        getByText: text => ({
          isVisible: async () => text === '这位联系人已不在目录中，只能查看。',
          or: () => ({ first: () => ({ waitFor: async () => events.push('reason') }) }),
        }),
      }),
    };
    const before = history;
    const refusal = await attempt(page, hidden, before.directId);
    verifyRoster(info, hinted ? [owner, peer] : [owner], hinted ? hint : absent);
    events.push('roster');
    verifyDenial({ ...refusal, writes: 0 }, before, structuredClone(before));
    expect(() => verifyDenial({ ...refusal, writes: 0 }, before, { ...before, directId: 'wrong' })).toThrow();
    for (const key of ['group', 'direct']) {
      expect(() => verifyDenial({ ...refusal, writes: 0 }, before, { ...before, [key]: ['new'] })).toThrow();
    }
    expect(events).toEqual(['direct', 'reason', 'roster']);
  });

  it('accepts a removed member or a single unverified row with a reason', () => {
    verifyRoster(info, [owner], absent);
    verifyRoster(info, [owner, peer], hint);
    expect(() => verifyRoster(info, [owner], hint)).toThrow();
    expect(() => verifyRoster(info, [owner, peer], { ...hint, hints: 0 })).toThrow();
    expect(() => verifyRoster(info, [owner, peer], { ...hint, actions: 1 })).toThrow();
    expect(() => verifyRoster(info, [owner, { ...peer, uidRef: 'two' }], hint)).toThrow();
    expect(() => verifyRoster(info, [owner, { user: 'other', uidRef: 'two' }], absent)).toThrow();
  });

  it('requires a refusal through the old entry and no possible or actual send', () => {
    verifyDenial(denial, history, history);
    for (const change of [{ opened: false }, { refused: false }, { editable: true }, { sendable: true }, { writes: 1 }]) {
      expect(() => verifyDenial({ ...denial, ...change }, history, history)).toThrow();
    }
    for (const key of ['group', 'direct']) {
      expect(() => verifyDenial(denial, history, { ...history, [key]: [...history[key], 'new'] })).toThrow();
    }
  });

  it('requires the reverse question in the same model turn as the new ID', () => {
    const turn = { id: 'q', reverse: true };
    verifyQuestion([turn], 'q', '倒序');
    expect(() => verifyQuestion([{ ...turn, id: 'old' }, { id: 'q', reverse: false }], 'q', '倒序')).toThrow();
  });

  it('rejects late dispatch and late replies even after a selected mention succeeded', () => {
    verifyPlainText('typed', [{ id: 'chosen' }], [{ replyTo: { messageId: 'chosen' } }]);
    expect(() => verifyPlainText('typed', [{ id: 'typed' }], [])).toThrow();
    expect(() => verifyPlainText('typed', [], [{ replyTo: { messageId: 'typed' } }])).toThrow();
  });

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
