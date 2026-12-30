// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { checkJourneys } from './support/registration.mjs';

import { verifyChoice, verifyRemoval, verifyRetry, verifyRename, verifyNoResend } from './support/agent-coverage.mjs';

describe('agent release coverage', () => checkJourneys({
  'F15.03': ['manual-group', 'cancel'],
  'F16.05': ['account-toggle', 'dependencies', 'last-key', 'connection', 'original'],
  'F16.09': ['model-selection', 'offline', 'reselect'],
  'F17.02': ['start-after-create', 'invalid-directory', 'unique', 'unknown'],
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
