// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';
import { checkJourneys } from './support/registration.mjs';

import assert from 'node:assert/strict';
import { evaluate, Unavailable } from './support/runtime.mjs';
import { reviewDisable, cancelledChats, monitorOriginal, verifiedSwitch, waitKeyResult, verifyAgentSend, verifyCancelledHistory, hasExchange, waitSharedAgent,
  checkKeyRead, checkOrgChange, orgRoster, recheckDisabled, completeDirectory, verifyDeletedChats, verifyLastMember, verifyCorrection, keyForLabel, disabledOutcome, verifyChoice, verifyRemoval, verifyRetry, verifyRename, verifyNoResend } from './support/agent-coverage.mjs';

describe('agent release coverage', () => checkJourneys({
  'F15.03': ['manual-group', 'cancel'],
  'F16.05': ['account-toggle', 'dependencies', 'last-key', 'connection', 'original'],
  'F16.09': ['model-selection', 'offline', 'reselect'],
  'F17.02': ['start-after-create', 'invalid-directory', 'unique', 'unknown', 'diagnostics'],
  'F17.03': ['agent-edit-checks', 'cancel', 'avatar', 'history', 'identities'],
  'F17.08': ['agent-delete', 'cancel', 'conversations', 'roster', 'busy', 'waiting'],
  'F17.09': ['agent-edit-checks', 'path', 'connections', 'no-inference', 'duplicate'],
  'F17.12': ['remove-harness', 'cancel', 'last-member'],
  'F17.13': ['agent-edit-checks', 'scope', 'advanced', 'conflict'],
}));

it('rejects dangling edges, stale entry points and removal of the last harness', () => {
  const lead = { ref: 'lead', role: 'harness' };
  const review = { ref: 'review', role: 'harness' };
  const backup = { ref: 'backup', role: 'harness' };
  const before = { members: [lead, review, backup], params: {
    'cell.entry': 'lead', 'cell.connections': [{ from: 'lead', to: 'review', on: 'done' }],
  } };
  const after = { members: [review, backup], params: { 'cell.entry': 'review' } };
  verifyRemoval(before, after, 'lead');
  for (const params of [
    {}, { 'cell.entry': 'backup' }, { 'cell.entry': 'lead' }, { 'cell.connections': before.params['cell.connections'] },
    { 'cell.members': { lead: {} } },
  ]) {
    expect(() => verifyRemoval(before, { ...after, params }, 'lead')).toThrow();
  }
  expect(() => verifyRemoval(before, { ...after, members: [] }, 'lead')).toThrow();
});

it('binds the selected model to the actual entry and original agent', () => {
  const configuration = { model: 'provider/model', harness: 'pi' };
  const binding = { configuration, bindingRef: 'binding', bindingRevision: 1 };
  const status = { agentId: 'id', member: 'b', binding, cell: { intentMatches: true, revision: 7 } };
  const cell = { revision: 7, members: ['a','b'].map(ref => ({ ref, role: 'harness' })),
    params: { 'cell.entry': 'b', 'cell.members': { b: configuration } } };
  const write = { params: { name: 'id', member: 'b', configuration }, result: status };
  const check = (read, current = cell) => verifyChoice(write, read, current, 'id', configuration.model);
  check(status);
  for (const change of [{ agentId: 'other' }, { member: 'a' }, { binding: null },
    { binding: { ...binding, bindingRevision: 2 } }, { cell: { ...status.cell, intentMatches: false } }]) {
    expect(() => check({ ...status, ...change })).toThrow();
  }
  expect(() => check(status, { ...cell, params: { ...cell.params, 'cell.entry': 'a' } })).toThrow();
});

it('requires the rename receipt and a matching read of the original object', () => {
  const agent = { agentId: 'id', displayName: 'CodeEdited' };
  const call = { params: { name: 'id', displayName: 'CodeEdited' }, result: { agent } };
  verifyRename(call, agent, 'id', 'CodeEdited');
  expect(() => verifyRename(call, { ...agent, displayName: 'Code' }, 'id', 'CodeEdited')).toThrow();
  expect(() => verifyRename(call, agent, 'another', 'CodeEdited')).toThrow();
});

it('rejects an extra send at any time during account recovery', () => {
  const read = { method: 'conversations.history' };
  verifyNoResend([read]);
  for (const method of ['message.send', 'conversations.post']) expect(() => verifyNoResend([{ method }, read])).toThrow();
});

it('requires a single creation and a successful retry on that same Agent', () => {
  const create = { method: 'agent.create', answer: { result: { created: true, agent: { agentId: 'a' } } } };
  const failed = { method: 'agent.start', params: { name: 'a' }, answer: { ok: false, code: 'HARNESS_CWD_MISSING' } };
  const retry = { ...failed, answer: { ok: true, result: { running: true } } };
  verifyRetry([create, failed, retry], 'a');
  for (const records of [
    [create, failed, create, retry], [create, failed], [create, failed, failed],
    [create, failed, { ...retry, params: { name: 'other' } }],
  ]) expect(() => verifyRetry(records, 'a')).toThrow();
});

it('requires contiguous list pages and excludes both conversation identifiers after deletion', () => {
  const chat = { documentId: 'doc', chat: 'legacy' };
  const page = (cursor, nextCursor, ...conversations) => ({
    method: 'conversations.list', params: { cursor, kinds: ['direct', 'group'] },
    answer: { ok: true, result: { ok: true, participant: 'user:a', recordAvailable: true, conversations, nextCursor } },
  });
  const group = { conversationId: 'group' };
  const last = page('b', null, group);
  const first = page(undefined, 'b', { conversationId: 'other' });
  for (const patch of [{ participant: 'user:b' }, { participant: undefined }, { recordAvailable: false },
    { pageCompleteness: 'syncing' }]) {
    const second = structuredClone(last);
    Object.assign(second.answer.result, patch);
    expect(completeDirectory([first, second], 'user:a')).toBeUndefined();
  }
  expect(completeDirectory([first, last], 'user:b')).toBeUndefined();
  for (const kinds of [['group'], ['direct'], undefined, ['group', 'direct']]) {
    const second = structuredClone(last);
    second.params.kinds = kinds;
    expect(completeDirectory([first, second], 'user:a')).toBeUndefined();
  }
  expect(completeDirectory([last], 'user:a')).toBeUndefined();
  expect(completeDirectory([page(undefined, 'a', group), last], 'user:a')).toBeUndefined();
  expect(completeDirectory([first, last], 'user:a')).toEqual([{ conversationId: 'other' }, group]);
  verifyDeletedChats([group], [chat], 'group');
  for (const row of [{ conversationId: 'doc' }, { conversationId: 'other', legacyConversationId: 'legacy' }]) {
    const rows = completeDirectory([page(undefined, 'b', row), last], 'user:a');
    expect(() => verifyDeletedChats(rows, [chat], 'group')).toThrow();
  }
});

it('accepts a blocked last member removal or a refused write only with unchanged revision and member', () => {
  const single = { revision: 4, members: [{ role: 'harness', ref: 'review' }] };
  const rejected = { params: { expectedRevision: 4, members: [] }, answer: { ok: false, code: 'INVALID_ARGUMENT' } };
  verifyLastMember(single, single, []);
  verifyLastMember(single, single, [rejected]);
  expect(() => verifyLastMember(single, { ...single, revision: 5 }, [rejected])).toThrow();
  expect(() => verifyLastMember(single, single, [rejected, rejected])).toThrow();
  expect(() => verifyLastMember(single, single, [{ ...rejected, answer: { ok: true } }])).toThrow();
});

it('checks binding and connections as well as the corrected responsibility', () => {
  const before = { cellId: 'c', revision: 3, params: {
    'cell.connections': [{ from: 'one', to: 'review', on: 'done' }] }, members: [{ ref: 'one' }, { ref: 'review' }] };
  const after = { ...before, revision: 4, params: { ...before.params, responsibility: 'fixed' } };
  const status = { agentId: 'a', member: 'one', binding: { bindingRef: 'ref' } };
  verifyCorrection(before, after, status, status, 'fixed');
  expect(() => verifyCorrection({ ...before, params: {} }, { ...after, params: { responsibility: 'fixed' } },
    status, status, 'fixed')).toThrow();
  expect(() => verifyCorrection(before, after, status, { ...status, binding: null }, 'fixed')).toThrow();
  expect(() => verifyCorrection(before, { ...after, params: { responsibility: 'fixed', 'cell.connections': [{}] } },
    status, status, 'fixed')).toThrow();
});

it('binds credential checks to unique stable ids even if rows reorder', () => {
  const keys = [{ keyId: 'aaa123456789abcd' }, { keyId: 'bbb987654321dcba' }];
  expect(keyForLabel(keys, 'bbb…dcba')).toBe(keys[1].keyId);
  expect(keyForLabel(keys, keys[0].keyId)).toBe(keys[0].keyId);
  expect(() => keyForLabel(keys, 'Key 1')).toThrow();
  expect(() => keyForLabel([...keys, { keyId: 'bbb123456789dcba' }], 'bbb…dcba')).toThrow();
});

it('never attributes a disabled provider from other requests, a send receipt or a successful fallback', () => {
  const target = { documentId: 'doc', chat: 'legacy', sent: 'q', agentId: 'a', uri: 'agent:code', actor: 'user:one' };
  const fail = { messageId: 'q', to: 'agent:code', from: 'user:one', conversationId: 'legacy', executionFailure: { reason: 'provider-disabled' } };
  const history = (...entries) => ({ method: 'conversations.history', params: { conversationId: 'doc' },
    answer: { ok: true, result: { conversationId: 'doc', legacyConversationId: 'legacy', entries,
      pageCompleteness: 'complete', recordAvailable: true, nextCursor: null, ok: true } } });
  expect(disabledOutcome([history(fail)], target)).toEqual(fail.executionFailure);
  expect(disabledOutcome([history({ ...fail, conversationId: 'doc' })], target)).toBeUndefined();
  expect(() => disabledOutcome([history({ replyTo: { messageId: 'q' } }), history(fail)], target)).toThrow();
  expect(() => disabledOutcome([history({ ...fail, states: [{ state: 'replied' }] })], target)).toThrow();
  expect(() => disabledOutcome([history(fail), history({ ...fail, states: [{ state: 'replied' }] })], target)).toThrow();
  expect(disabledOutcome([history({ ...fail, from: 'user:other' })], target)).toBeUndefined();
  expect(disabledOutcome([history(), history(fail)], target)).toEqual(fail.executionFailure);
  expect(disabledOutcome([history(fail)], { ...target, uri: 'agent:other' })).toBeUndefined();
  expect(disabledOutcome([history({ ...fail, messageId: 'other' })], target)).toBeUndefined();
  expect(disabledOutcome([history(fail)], { ...target, chat: 'elsewhere' })).toBeUndefined();
  expect(disabledOutcome([{ method: 'message.send', answer: { ok: true, result: fail } }], target)).toBeUndefined();
  expect(() => disabledOutcome([history(fail), history({ from: 'agent:code', replyTo: { messageId: 'q' } })], target)).toThrow();
});

it('requires a separate original-question read on each recheck and ignores unrelated first pages', async () => {
  const target = { documentId: 'doc', chat: 'legacy', sent: 'q', agentId: 'a', uri: 'agent:code', actor: 'user:one' };
  const failure = { reason: 'provider-disabled' };
  const entry = { messageId: 'q', conversationId: 'legacy', to: 'agent:code', from: 'user:one', executionFailure: failure };
  const history = (...entries) => ({ method: 'conversations.history', params: { conversationId: 'doc' },
    answer: { ok: true, result: { ok: true, recordAvailable: true, pageCompleteness: 'complete',
      nextCursor: null, conversationId: 'doc', legacyConversationId: 'legacy', entries } } });
  const calls = [history(entry)];
  let clicks = 0;
  const check = () => recheckDisabled(calls, target, failure, async () => {
    calls.push(history());
    if (++clicks <= 2) setTimeout(() => calls.push(history(entry)), 5);
  }, 300);
  await check();
  await check();
  expect(clicks).toBe(2);
  await expect(check()).rejects.toThrow();
});

it('blocks an unscoped connection read and refuses another key', () => {
  const request = { params: { provider: 'local', keyId: 'selected' }, answer: { ok: true } };
  checkKeyRead([request], 'local', 'selected');
  expect(() => checkKeyRead([request], 'local', 'other')).toThrow();
  expect(() => checkKeyRead([{ params: { harness: 'pi' } }], 'local', 'selected')).toThrow();
});

it('requires a complete roster for the selected organization and ignores local-only targets', () => {
  const row = { targetUri: 'uri', agentId: 'one', orgs: ['red'], deliverable: true };
  const directory = { orgDirectoryStatus: { red: 'ok', blue: 'ok', gray: 'partial' },
    targets: [row, { targetUri: 'local', agentId: 'two' }] };
  expect(orgRoster(directory, 'red')).toEqual([row]);
  expect(orgRoster(directory, 'blue')).toEqual([]);
  expect(() => orgRoster(directory, 'gray')).toThrow();
  expect(() => orgRoster(directory, 'missing')).toThrow();
});

it('distinguishes cancelling an organization switch from committing it', () => {
  checkOrgChange(true, 'one', 'one', 'two');
  checkOrgChange(false, 'two', 'one', 'two');
  expect(() => checkOrgChange(true, 'two', 'one', 'two')).toThrow();
  expect(() => checkOrgChange(false, 'one', 'one', 'two')).toThrow();
});

const agent = { uri: 'agent:code', agentId: 'stable' };
const actor = 'user:one';
const sent = { messageId: 'q', conversationId: 'legacy', from: actor, to: agent.uri, message: 'ask' };
const reply = { messageId: 'a', conversationId: 'legacy', from: agent.uri, to: actor, message: 'answer' };
const question = { sent: 'q', id: 'a', documentId: 'doc', chat: 'legacy', expected: 'answer' };
const history = { ok: true, conversationId: 'doc', legacyConversationId: 'legacy', recordAvailable: true,
  pageCompleteness: 'complete', nextCursor: null, entries: [sent, reply] };
const call = { method: 'message.send', params: { to: [agent.uri], idempotencyKey: 'op', message: 'ask' },
  answer: { ok: true, result: { actingPrincipal: actor, ok: true, operationId: 'op', messageId: 'q', conversationId: 'legacy',
    deliveries: [{ target: agent.uri, messageId: 'q', accepted: true }] } } };

function disableReview(mode) {
  const calls = [];
  const target = { provider: 'example', scope: 'key', keyId: 'first' };
  const preview = { ...target, action: 'disable' };
  const impactVersion = 'a'.repeat(64);
  const write = { ...target, enabled: false, impactVersion };
  const send = (method, params, result) => calls.push({ method, params, answer: { ok: true, result } });
  const item = { click() {
    send('user.provider.impact', preview, {
      ...preview, change: 'write', impactVersion, keyId: mode === 'wrong' ? 'second' : 'first',
    });
    if (mode === 'early') send('user.provider.setEnabled', write);
  } };
  const clicks = [];
  const dialog = {
    waitFor: async () => {},
    getByRole: (_, { name }) => ({ click() {
      clicks.push(name);
      if (name === '取消' && mode !== 'leak') return;
      send('user.provider.setEnabled', mode === 'stale' ? { ...write, impactVersion: 'b'.repeat(64) } : write);
      if (mode === 'twice') send('user.provider.setEnabled', write);
    } }),
  };
  const view = { calls, page: { getByRole: () => dialog } };
  return { clicks, write, run: inspect => reviewDisable(view, item, target, inspect) };
}

it('F16.05 cancels the preview without writing and confirms the exact reviewed Key once', async () => {
  const review = disableReview('ok');
  await review.run((_, result) => expect(result.keyId).toBe('first'));
  expect(review.clicks).toEqual(['取消']);
  expect(await review.run()).toEqual(review.write);
  expect(review.clicks).toEqual(['取消', '确认停用']);
});

it.each(['wrong', 'early', 'stale', 'twice', 'leak'])('F16.05 rejects invalid disable flows (%s)', async mode => {
  const review = disableReview(mode);
  await expect(review.run(mode === 'leak' ? () => {} : undefined)).rejects.toMatchObject({ code: 'ERR_ASSERTION' });
  if (mode === 'wrong' || mode === 'early') expect(review.clicks).not.toContain('确认停用');
});

it('F16.05 checks the stable Agent, canonical address and actual sender on the accepted send', () => {
  verifyAgentSend(call, agent, agent, actor, question);
  expect(() => verifyAgentSend(call, agent, { ...agent, agentId: 'new' }, actor, question)).toThrow();
  expect(() => verifyAgentSend(call, agent, agent, 'user:two', question)).toThrow();
  for (const bad of ['address', 'target', 'message', 'refused']) {
    const changed = structuredClone(call);
    const delivery = changed.answer.result.deliveries[0];
    if (bad === 'address') changed.params.to = [agent.agentId];
    if (bad === 'target') delivery.target = agent.agentId;
    if (bad === 'message') delivery.messageId = 'other';
    if (bad === 'refused') delivery.accepted = false;
    expect(() => verifyAgentSend(changed, agent, agent, actor, question)).toThrow();
  }
});

it('F16.05 separates a wrong Key from a missing receipt and a generic directory read', () => {
  const wrong = { params: { provider: 'local', keyId: 'other' } };
  const generic = { params: { provider: 'local' } };
  expect(() => checkKeyRead([generic, wrong], 'local', 'selected')).toThrow(assert.AssertionError);
  expect(() => checkKeyRead([generic], 'local', 'selected')).toThrow(Unavailable);
  expect(() => checkKeyRead([{ params: { provider: 'local', keyId: 'selected' } }], 'local', 'selected')).toThrow(Unavailable);
});

it.each(['agent.start', 'user.provider.setEnabled', 'message.send', 'conversations.post'])(
  'F16.05 rejects %s on a read-only recheck', async method => {
    const failure = { reason: 'provider-disabled' };
    const calls = [];
    const target = { ...question, agentId: agent.agentId, uri: agent.uri, actor };
    await expect(recheckDisabled(calls, target, failure, async () => {
      calls.push({ method }, { method: 'conversations.history', params: { conversationId: 'doc' },
        answer: { ok: true, result: { ...history, entries: [{ ...sent, executionFailure: failure }] } } });
    }, 80)).rejects.toThrow(assert.AssertionError);
  },
);

it('F17.08 requires explicit group and direct scope and checks availability before IDs on cancellation', () => {
  const page = { method: 'conversations.list', params: {}, answer: { ok: true, result: { ok: true,
    participant: actor, nextCursor: null, recordAvailable: true, conversations: [] } } };
  expect(completeDirectory([page], actor)).toBeUndefined();
  expect(completeDirectory([{ ...page, params: { kinds: ['direct', 'group'] } }, page], actor)).toEqual([]);
  const chat = { ...question, expected: 'ask' };
  expect(() => verifyCancelledHistory({ recordAvailable: false }, chat)).toThrow(Unavailable);
  expect(() => verifyCancelledHistory({ ...history, conversationId: 'other' }, chat)).toThrow(assert.AssertionError);
  verifyCancelledHistory({ ...history, entries: [sent, { ...reply, message: 'ask' }] }, chat);
});

it('F17.03 requires a fresh history with each user and Agent on the correct side', () => {
  const read = entries => ({ method: 'conversations.history', params: { conversationId: 'doc' },
    answer: { ok: true, result: { ...history, entries } } });
  const verify = calls => hasExchange(calls, question, agent.uri, actor);
  const beforeSwitch = [read([sent, reply])];
  const since = beforeSwitch.length;
  expect(verify(beforeSwitch.slice(since))).toBe(false);
  beforeSwitch.push(read([sent, reply]));
  expect(verify(beforeSwitch.slice(since))).toBe(true);
  expect(verify([])).toBe(false);
  expect(verify([read([sent, reply])])).toBe(true);
  expect(() => verify([read([{ ...sent, from: 'user:two' }, reply])])).toThrow();
  expect(() => verify([read([sent, { ...reply, to: 'user:two' }])])).toThrow();
  expect(() => verify([read([sent, { ...reply, from: actor }])])).toThrow();
});

it('F17.03 distinguishes a still syncing directory from a complete roster missing the Agent', async () => {
  const page = status => ({ orgDirectoryStatus: { shared: status }, targets: [] });
  const wait = status => waitSharedAgent(async () => [page(status), page('ok')], 'shared', agent, 50);
  await expect(wait('syncing')).rejects.toThrow(Unavailable);
  await expect(wait('ok')).rejects.toThrow(assert.AssertionError);
});

const pageRead = entries => ({ method: 'conversations.history', params: { conversationId: 'doc' },
  answer: { ok: true, result: { ...history, entries } } });

it.each(['reply', 'replied', 'unavailable', 'valid'])('F16.05 rechecks cumulative history after %s', async mode => {
  const target = { ...question, agentId: agent.agentId, uri: agent.uri, actor };
  const failure = { reason: 'provider-disabled' };
  const old = { ...sent, executionFailure: failure };
  const pending = pageRead([old]);
  const calls = [pageRead([old]), { ...pending, answer: undefined }];
  const operation = monitorOriginal(calls, 0, target, failure, async () => {
    if (mode === 'unavailable') {
      calls[1].answer = pageRead([{ ...reply, replyTo: { messageId: sent.messageId } }]).answer;
      throw new Unavailable();
    }
    const other = { ...reply, messageId: 'new', replyTo: { messageId: 'retry' } };
    const entries = [old, other];
    if (mode === 'reply') entries.push({ ...reply, replyTo: { messageId: sent.messageId } });
    if (mode === 'replied') entries[0] = { ...old, states: [{ state: 'replied' }] };
    calls.push(pageRead(entries));
  });
  if (mode === 'valid') await operation;
  else await expect(operation).rejects.toThrow(assert.AssertionError);
});

it('F16.05 keeps a missing recheck blocked when the original has no reply', async () => {
  const target = { ...question, agentId: agent.agentId, uri: agent.uri, actor };
  const failure = { reason: 'provider-disabled' };
  const calls = [pageRead([{ ...sent, executionFailure: failure }])];
  await expect(monitorOriginal(calls, 0, target, failure, async () => {
    throw new Unavailable();
  })).rejects.toThrow(Unavailable);
});

it.each([
  ['pending', 'BLOCKED'], ['wrong-key', 'FAIL'], ['stuck', 'FAIL'], ['ready', 'PASS'], ['late', 'PASS'],
  ['last', 'PASS'], ['mixed-error', 'FAIL'], ['mixed-stuck', 'FAIL'], ['mixed-ready', 'PASS'],
])('F16.05 connection step for %s receipt reports %s', async (mode, expected) => {
  const request = { method: 'user.provider.models', params: {
    provider: 'local', keyId: mode === 'wrong-key' ? 'other' : 'selected',
  } };
  if (['ready', 'stuck', 'mixed-stuck', 'mixed-ready'].includes(mode)) request.answer = { ok: true };
  if (mode === 'mixed-error') request.answer = { ok: false };
  const generic = { method: request.method, params: { provider: 'local' }, answer: { ok: true } };
  const calls = mode.startsWith('mixed-') ? [generic, request] : [request];
  let polls = 0;
  const id = 'F16.05';
  const report = await evaluate({ cases: { [id]: ['connection'] } }, {
    [id]: ({ probe }) => probe('connection', () => waitKeyResult({ calls }, 0, 'local', 'selected', async () => {
      polls++;
      if (mode === 'last' || (mode === 'late' && polls > 1)) request.answer = { ok: true };
      return ['ready', 'late', 'last', 'mixed-ready'].includes(mode);
    }, mode === 'late' ? 1000 : 50)),
  });
  expect(report.results[id].connection).toBe(expected);
  if (mode === 'wrong-key' || mode === 'mixed-error') expect(polls).toBe(0);
  if (mode === 'last') expect(polls).toBe(1);
});

it.each([[true, 'PASS'], [false, 'FAIL']])(
  'F16.05 joins a receipt between the final poll and deadline with the current row (ready=%s)',
  async (visible, expected) => {
    vi.useFakeTimers();
    try {
      const request = { method: 'user.provider.models', params: { provider: 'local', keyId: 'selected' } };
      const ready = vi.fn().mockResolvedValueOnce(true).mockResolvedValue(visible);
      const id = 'F16.05';
      const report = evaluate({ cases: { [id]: ['connection'] } }, {
        [id]: ({ probe }) => probe('connection', () =>
          waitKeyResult({ calls: [request] }, 0, 'local', 'selected', ready, 50)),
      });
      await vi.advanceTimersByTimeAsync(25);
      expect(ready).toHaveBeenCalledTimes(1);
      request.answer = { ok: true };
      await vi.advanceTimersByTimeAsync(75);
      expect((await report).results[id].connection).toBe(expected);
      expect(ready).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  },
);

it('F17.03 excludes menu-time history and requires the active shared organization before asking', async () => {
  const calls = [];
  const page = {
    getByRole: () => ({ click: async () => calls.push(pageRead([sent, reply])) }),
    locator: () => ({ getAttribute: async () => 'shared' }),
    keyboard: { press: async () => {} },
  };
  const select = async () => calls.push(pageRead([sent, reply]));
  await expect(verifiedSwitch({ calls, page }, select, 'local')).rejects.toThrow(assert.AssertionError);
  const start = await verifiedSwitch({ calls, page }, select, 'shared');
  expect(hasExchange(calls.slice(start), question, agent.uri, actor)).toBe(false);
  calls.push(pageRead([sent, reply]));
  expect(hasExchange(calls.slice(start), question, agent.uri, actor)).toBe(true);
});

it('F17.08 checks both histories against the confirmed directory during a pending refresh', async () => {
  const chats = [question, { ...question, chat: 'another', documentId: 'other' }];
  const request = { method: 'conversations.list', params: { kinds: ['direct', 'group'] } };
  const calls = [{ ...request, answer: { ok: true, result: { ok: true, participant: actor, nextCursor: null,
    recordAvailable: true, conversations: chats.map(chat => ({
      conversationId: chat.documentId, legacyConversationId: chat.chat,
    })) } } }];
  const reads = [];
  await cancelledChats(() => completeDirectory(calls, actor), chats, async key => {
    reads.push(key);
    if (reads.length === 1) calls.push(request);
    const chat = chats[reads.length - 1];
    return { ...history, conversationId: chat.documentId, legacyConversationId: chat.chat, nextCursor: null,
      entries: [sent, reply].map(row => ({ ...row, message: chat.expected })) };
  });
  expect(reads).toEqual(['history:doc', 'history:other']);
});

it.each([true, false])('F17.08 validates the full directory before unreadable history, missing=%s', async missing => {
  const chats = [question, { ...question, chat: 'another', documentId: 'other' }];
  const directory = chats.map(chat => ({ conversationId: chat.documentId, legacyConversationId: chat.chat }));
  let reads = 0;
  const operation = cancelledChats(() => missing ? directory.slice(0, 1) : directory, chats, async () => {
    reads++;
    return { recordAvailable: false };
  });
  await expect(operation).rejects.toThrow(missing ? assert.AssertionError : Unavailable);
  expect(reads).toBe(missing ? 0 : 1);
});
