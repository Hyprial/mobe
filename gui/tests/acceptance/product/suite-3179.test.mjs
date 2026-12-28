// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { checkJourneys } from './support/registration.mjs';
import {
  running, stopped, verifyStart, verifyHistory, verifyBinding, verifyCreated, reconciled,
} from './support/agents.mjs';

const cases = {
  'F15.05': [
    'reset-main',
    'cancel',
    'access',
    'context',
    'setup',
    'configuration',
    'history'
  ],
  'F17.01': [
    'create',
    'draft',
    'add-account',
    'defaults',
    'feedback',
    'two-running',
    'same-harness',
    'assistant',
    'invalid-directory',
    'correct-directory',
    'start-failure',
    'next-step',
    'diagnostics',
    'repair-directory',
    'retry-start',
    'organisation',
    'open-chat',
    'independent-stop',
    'independent-start'
  ],
  'F17.06': [
    'lifecycle',
    'independent',
    'restart',
    'history',
    'pending',
    'unknown'
  ],
  'F17.07': [
    'reset-worker',
    'cancel',
    'context',
    'configuration',
    'directory',
    'unknown',
    'history',
    'preview',
    'identity',
    'tools',
    'grants',
    'files',
    'other-account',
    'group',
    'org',
    'platform'
  ]
};

describe('agent journeys', () => {
  checkJourneys(cases);

  it('rejects a lost member binding even with unchanged configuration fields', () => {
    const status = {
      agentId: 'code', member: 'worker', cell: { intentMatches: true },
      binding: { bindingRef: 'ref', bindingRevision: 1, configuration: { harness: 'pi', model: 'local/model' } },
    };
    verifyBinding(status, structuredClone(status), 'code');
    for (const change of [{ binding: null }, { member: 'other' }, { agentId: 'other' },
      { binding: { ...status.binding, configuration: { harness: 'pi', model: 'wrong' } } },
      { cell: { intentMatches: false } }]) {
      expect(() => verifyBinding(status, { ...status, ...change }, 'code')).toThrow();
    }
    expect(() => verifyBinding({ ...status, binding: null }, { ...status, binding: null }, 'code')).toThrow();
  });

  it('requires exactly one confirmed Notes creation with the reviewed duty and path', () => {
    const old = [{ agentId: 'main', actor: 'Assistant' }];
    const agent = { agentId: 'new', actor: 'Notes', cwd: '/data' };
    const call = { method: 'agent.create', params: { name: 'Notes' }, answer: { ok: true, result: { created: true, agent } } };
    const check = (before, writes, current, duty = '核对资料') =>
      verifyCreated(old, before, writes, current, duty, '/data');
    check(old, [call], [...old, agent]);
    expect(() => check([...old, agent], [call], [...old, agent])).toThrow();
    expect(() => check(old, [call, call], [...old, agent])).toThrow();
    expect(() => check(old, [call], [...old, { ...agent, cwd: '/elsewhere' }])).toThrow();
    expect(() => check(old, [call], [...old, agent], '其他')).toThrow();
    expect(() => check(old, [call], [...old, agent, { agentId: 'extra' }])).toThrow();
  });

  it('rejects an early refresh even if it finishes after the write failed', () => {
    const list = { method: 'agent.list', answer: { ok: true, result: { agents: [{ agentId: 'original' }] } } };
    const original = row => row.agentId === 'original';
    expect(reconciled([list], 1, original)).toBe(false);
    expect(reconciled([list, list], 1, original)).toBe(true);
    expect(reconciled([list, list], 1, row => row.agentId === 'different')).toBe(false);
    expect(reconciled([list], undefined, original)).toBe(false);
  });

  it('requires an actual start of the created Agent in the repaired directory', () => {
    const result = { accepted: true, running: true };
    const params = { name: 'stable-id', cwd: '/repaired', harness: 'pi' };
    const check = (input, response) => verifyStart({ ...params, ...input }, { ...result, ...response },
      'stable-id', '/repaired');
    check();
    expect(() => check({ name: 'same-display-name' })).toThrow();
    expect(() => check({ cwd: '/old' })).toThrow();
    expect(() => check({ harness: 'other' })).toThrow();
    expect(() => check({}, { accepted: false })).toThrow();
    expect(() => check({}, { running: false })).toThrow();
  });

  it('rejects old questions, replies and copied content in readback or visible history', () => {
    const old = { id: 'answer', sent: 'question' };
    verifyHistory(old, [], []);
    for (const messageId of [old.id, old.sent]) {
      expect(() => verifyHistory(old, [{ messageId }], [])).toThrow();
      expect(() => verifyHistory(old, [], [messageId])).toThrow();
    }
    expect(() => verifyHistory(old, [{ messageId: 'copy', message: '红茶' }], [])).toThrow();
  });

  it('never treats a missing or stale run state as a running Agent', () => {
    expect(running({})).toBe(false);
    expect(stopped({})).toBe(false);
    expect(running({ runState: { baseState: 'idle', observationHealth: 'stale' } })).toBe(false);
    expect(running({ runState: { baseState: 'idle', observationHealth: 'current' } })).toBe(true);
  });
});
