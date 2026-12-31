// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { beforeOpen, checkPosted, checkQuotePreview, readConfirmed, receivedPage } from './support/conversation-checks.mjs';
import { checkJourneys } from './support/registration.mjs';
import { evaluate, Unavailable } from './support/runtime.mjs';
import { reselectAndCheck, verifyReply, verifyQuestion, verifyPlainText } from './support/replies.mjs';
import { attempt, checkRevocation, verifyRoster, verifyDenial, verifySnapshot } from './support/revocation.mjs';

const cases = {
  'F10.02': ['private-reply', 'cancel', 'roundtrip', 'isolation'],
  'F10.08': ['group-read', 'visible', 'independent'],
  'F12.03': ['quote-reply', 'target', 'cancel', 'replace', 'manual'],
  'F07.03': [
    'direct',
    'no-refresh',
    'draft',
    'roundtrip',
    'roster',
    'add-member',
    'group-exchange',
    'history-before',
    'denial',
    'zero-writes',
    'history-kept'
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

describe('conversation acceptance evidence', () => {
  const info = { group: 'g.a', uidA: 'a', uidB: 'b', bodyB: 'hello' };
  const quote = { messageId: 'q', from: 'agent', excerpt: 'first\nsecond' };
  const expected = { text: '@Code 倒序', mentions: ['agent'], quote };
  const params = { conversationId: info.group, message: expected.text, mentions: expected.mentions, replyTo: 'q' };
  const result = { conversationId: info.group, actingPrincipal: 'user:b', messageId: 'm' };
  const row = { ...params, messageId: 'm', from: 'user:b', replyTo: quote };

  it('rejects a shared extra prefix on either side of a group reply', () => {
    checkPosted(info, expected, { params, result }, row);
    const message = '@Code ' + expected.text;
    expect(() => checkPosted(info, expected, { params: { ...params, message }, result }, { ...row, message })).toThrow();
  });

  it('binds the group receipt and the peer author, target and excerpt', () => {
    for (const change of [{ conversationId: 'g.other' }, { from: 'user:a' }, { messageId: 'stale' },
      { replyTo: { ...quote, from: 'other' } }, { replyTo: { ...quote, excerpt: 'other' } }]) {
      expect(() => checkPosted(info, expected, { params, result }, { ...row, ...change })).toThrow();
    }
    expect(() => checkPosted(info, expected, { params, result: { ...result, conversationId: 'g.other' } }, row)).toThrow();
  });

  it('does not allow a residual quote after cancellation', () => {
    const plain = { text: 'hello', mentions: [] };
    const sent = { params: { conversationId: info.group, message: plain.text }, result };
    const back = { ...row, message: plain.text, replyTo: undefined, mentions: [] };
    checkPosted(info, plain, sent, back);
    expect(() => checkPosted(info, plain, sent, { ...back, replyTo: { excerpt: 'stale' } })).toThrow();
  });

  it('matches the quote inside the sent row and requires its removal on cancel', () => {
    const preview = { id: 'q', name: 'Code', excerpt: quote.excerpt };
    const rendered = { body: expected.text, button: true, author: true, excerpt: true };
    checkQuotePreview([preview], quote, 'Code', rendered, expected.text);
    checkQuotePreview([], undefined, undefined, rendered, expected.text);
    for (const change of [{ id: 'old' }, { name: 'other' }, { excerpt: 'other' }]) {
      expect(() => checkQuotePreview([{ ...preview, ...change }], quote, 'Code', rendered, expected.text)).toThrow();
    }
    expect(() => checkQuotePreview([preview], undefined, undefined, rendered, expected.text)).toThrow();
  });

  it.each(['body', 'button', 'author', 'excerpt'])('requires visible %s in the matching message row', part => {
    const preview = { id: 'q', name: 'Code', excerpt: quote.excerpt };
    const rendered = { body: expected.text, button: true, author: true, excerpt: true };
    checkQuotePreview([preview], quote, 'Code', rendered, expected.text);
    expect(() => checkQuotePreview([preview], quote, 'Code', { ...rendered, [part]: false }, expected.text)).toThrow();
  });

  it('rejects a missing manual mention in the receiving history', () => {
    const manual = { ...expected, quote: undefined };
    const post = { params: { ...params, replyTo: undefined }, result };
    const received = { ...row, replyTo: undefined };
    checkPosted(info, manual, post, received);
    expect(() => checkPosted(info, manual, post, { ...received, mentions: undefined })).toThrow();
  });

  it('rejects a residual mention after cancellation', () => {
    const plain = { text: 'hello', mentions: [] };
    const post = { params: { message: plain.text, conversationId: info.group }, result };
    const received = { ...row, message: plain.text, replyTo: undefined };
    expect(() => checkPosted(info, plain, post, received)).toThrow();
  });

  const head = { conversationId: 'c.local', legacyConversationId: 'shared', peer: 'user:b' };
  const page = { ...head, ok: true, entries: [{ kind: 'message', messageId: 'm', message: info.bodyB,
    from: 'user:b', to: 'user:a', conversationId: 'shared' }] };
  const receive = (legacy, document) => receivedPage(info, 'A', [
    { method: 'conversations.list', answer: { ok: true, result: { conversations: [head] } } },
    { method: 'conversations.history', params: { conversationId: document }, answer: { ok: true, result: page } },
  ], { messageId: 'm', conversationId: legacy });

  it('checks the original conversation on the private receipt', () => {
    expect(receive('shared', 'c.local')).toBe(page);
    expect(() => receive('another', 'c.local')).toThrow();
  });

  it('checks the local history request separately from the legacy ID', () => {
    expect(() => receive('shared', 'c.wrong')).toThrow();
  });

  const mark = () => ({ method: 'conversations.read.mark', params: { conversationId: info.group, throughMessageId: 'm' } });
  const answer = { ok: true, result: { conversationId: info.group, lastReadMessageId: 'm', unreadCount: 0 } };

  it('rejects a pending mark before opening even when it completes later', () => {
    const call = mark();
    expect(() => beforeOpen([call], info.group, 'm')).toThrow();
    call.answer = answer;
    expect(readConfirmed([call], info.group, 'm', 1)).toBe(false);
  });

  const immediate = ['click', 'visible', 'request'];
  it.each([
    ['request before the click', ['request', 'click', 'visible']],
    ['request before the message is shown', ['click', 'request', 'visible']],
    ['hidden message', ['click', 'request']],
  ])('rejects a late confirmation after a %s', (_, events) => {
    const calls = [];
    const since = beforeOpen(calls, info.group, 'm');
    calls.push({ ...mark(), answer });
    expect(() => readConfirmed(calls, info.group, 'm', since, events)).toThrow();
  });

  it('accepts a mark issued immediately on render and only its own response', () => {
    const call = mark();
    expect(readConfirmed([call], info.group, 'm', 0, immediate)).toBe(false);
    call.answer = answer;
    expect(readConfirmed([call], info.group, 'm', 0, immediate)).toBe(true);
    expect(() => readConfirmed([mark(), call], info.group, 'm', 0, immediate)).toThrow();
  });

  it('requires a new matching confirmation for the opened group', () => {
    const calls = [mark()];
    calls[0].params.conversationId = 'g.other';
    const since = beforeOpen(calls, info.group, 'm');
    calls.push(mark());
    expect(readConfirmed(calls, info.group, 'm', since, immediate)).toBe(false);
    calls[1].answer = answer;
    expect(readConfirmed(calls, info.group, 'm', since, immediate)).toBe(true);
    calls[1].answer = { ok: true, result: { ...answer.result, conversationId: 'g.other' } };
    expect(() => readConfirmed(calls, info.group, 'm', since, immediate)).toThrow();
  });
});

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
  const history = { directId: 'verified', groupId: 'room', group: ['g1', 'g2'], direct: ['d1', 'd2'] };
  const receipts = structuredClone(history);
  const denial = { opened: true, refused: true, editable: false, sendable: false, writes: 0 };

  it.each([
    { direct: [] }, { group: [] }, { group: [], direct: [] }, { directId: 'elsewhere' }, { groupId: 'wrong' },
    { direct: history.group, group: history.direct }, { direct: ['d2'] }, { group: ['g1'] },
    { direct: ['d1', 'd2', 'g1'] }, { group: ['g1', 'g2', 'd1'] }, { direct: ['d1', 'd2', 'd2'] },
  ])('rejects equal but unrelated snapshots %#', changes => {
    const unrelated = { ...history, ...changes };
    expect(() => verifySnapshot(unrelated, receipts)).toThrow();
  });

  async function revoke({
    evidence = receipts, before = history, after = history, sent = 0, refusal = denial,
    prepareError, revokeError, acknowledged = true,
  }) {
    const events = [];
    const cases = { direct: ['recovery', 'history-before', 'history-kept', 'denial', 'zero-writes'] };
    const report = await evaluate({ cases }, {
      direct: steps => checkRevocation(steps, evidence, {
        prepare: async () => {
          events.push('prepare');
          if (prepareError) throw prepareError;
        },
        control: async op => {
          events.push(op);
          if (op === 'history') return events.includes('revoke') ? after : before;
          if (revokeError) throw revokeError;
          return acknowledged;
        },
        writes: () => events.includes('check') ? sent : 0,
        check: async id => {
          expect(id).toBe('verified');
          events.push('check');
          return refusal;
        },
        checkRoster: async () => events.push('roster'),
      }),
    });
    return { events, ...report.results.direct };
  }

  it.each([
    ['BLOCKED', new Unavailable()],
    ['FAIL', new Error('control failed')],
  ])('records %s for interrupted revocation even after roster readiness', async (recovery, error) => {
    const pending = { 'history-kept': 'BLOCKED', denial: 'BLOCKED', 'zero-writes': 'BLOCKED' };
    expect(await revoke({ prepareError: error })).toEqual({
      events: ['prepare'], recovery, 'history-before': 'BLOCKED', ...pending,
    });
    expect(await revoke({ revokeError: error })).toEqual({
      events: ['prepare', 'history', 'revoke'], recovery, 'history-before': 'PASS', ...pending,
    });
  });

  it.each(['direct', 'group'])('preserves a failed %s history baseline when revocation is unavailable', async key => {
    const result = await revoke({ before: { ...history, [key]: [] }, revokeError: new Unavailable() });
    expect(result).toEqual({
      events: ['prepare', 'history', 'revoke'],
      'history-before': 'FAIL', recovery: 'BLOCKED',
      'history-kept': 'BLOCKED', denial: 'BLOCKED', 'zero-writes': 'BLOCKED',
    });
  });

  it('does not check a revoked identity without a positive acknowledgement', async () => {
    expect(await revoke({ acknowledged: false })).toEqual({
      events: ['prepare', 'history', 'revoke'], recovery: 'FAIL', 'history-before': 'PASS',
      'history-kept': 'BLOCKED', denial: 'BLOCKED', 'zero-writes': 'BLOCKED',
    });
  });

  it('keeps refusal and zero writes independent of unavailable or incorrect evidence', async () => {
    expect(await revoke({})).toEqual({
      events: ['prepare', 'history', 'revoke', 'check', 'roster', 'history'], recovery: 'PASS',
      'history-before': 'PASS', 'history-kept': 'PASS', denial: 'PASS', 'zero-writes': 'PASS',
    });
    for (const key of ['group', 'direct']) {
      expect(await revoke({ evidence: { ...receipts, [key]: [] } })).toMatchObject({
        'history-before': 'BLOCKED', 'history-kept': 'BLOCKED', recovery: 'BLOCKED',
        denial: 'PASS', 'zero-writes': 'PASS',
      });
      expect(await revoke({ before: { ...history, [key]: [] } })).toMatchObject({
        'history-before': 'FAIL', 'history-kept': 'BLOCKED', recovery: 'FAIL', denial: 'PASS', 'zero-writes': 'PASS',
      });
      expect(await revoke({ after: { ...history, [key]: [...history[key], 'new'] } })).toMatchObject({
        'history-kept': 'FAIL', recovery: 'FAIL', 'zero-writes': 'PASS',
      });
    }
    expect(await revoke({ after: { ...history, directId: 'wrong' } })).toMatchObject({ 'history-kept': 'FAIL' });
    expect(await revoke({ sent: 1 })).toMatchObject({ recovery: 'FAIL', 'zero-writes': 'FAIL', denial: 'PASS' });
    expect(await revoke({ refusal: { ...denial, refused: false } })).toMatchObject({
      recovery: 'FAIL', denial: 'FAIL', 'zero-writes': 'PASS', 'history-kept': 'PASS',
    });
  });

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
    verifyDenial(refusal);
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
    verifyDenial(denial);
    for (const change of [{ opened: false }, { refused: false }, { editable: true }, { sendable: true }]) {
      expect(() => verifyDenial({ ...denial, ...change })).toThrow();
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
