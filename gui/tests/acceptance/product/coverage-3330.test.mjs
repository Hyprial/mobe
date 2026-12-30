// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { checkJourneys } from './support/registration.mjs';

import { verifyRemoval, verifyRetry } from './support/agent-coverage.mjs';

describe('agent release coverage', () => checkJourneys({
  'F15.03': ['manual-group', 'cancel'],
  'F16.05': ['account-toggle', 'dependencies', 'last-key', 'connection', 'original'],
  'F16.09': ['model-selection', 'offline', 'reselect'],
  'F17.02': ['start-after-create', 'invalid-directory', 'unique'],
  'F17.03': ['agent-edit-checks', 'cancel', 'avatar', 'history'],
  'F17.08': ['agent-delete', 'cancel', 'conversations', 'roster', 'busy'],
  'F17.09': ['agent-edit-checks', 'path', 'connections', 'no-inference'],
  'F17.12': ['remove-harness', 'cancel', 'last-member'],
  'F17.13': ['agent-edit-checks', 'scope', 'advanced', 'conflict'],
}));

it('rejects dangling edges, stale entry points and removal of the last harness', () => {
  const lead = { ref: 'lead', role: 'harness' };
  const review = { ref: 'review', role: 'harness' };
  const before = { members: [lead, review], params: {
    'cell.entry': 'lead', 'cell.connections': [{ from: 'lead', to: 'review', on: 'done' }],
  } };
  const after = { members: [review], params: {} };
  verifyRemoval(before, after, 'lead');
  for (const params of [
    { 'cell.entry': 'lead' }, { 'cell.connections': before.params['cell.connections'] },
    { 'cell.members': { lead: {} } },
  ]) {
    expect(() => verifyRemoval(before, { ...after, params }, 'lead')).toThrow();
  }
  expect(() => verifyRemoval(before, { ...after, members: [] }, 'lead')).toThrow();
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
