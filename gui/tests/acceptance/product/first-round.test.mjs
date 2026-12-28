// @vitest-environment node
import { execFileSync } from 'node:child_process';
import { readFileSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { evaluate } from './support/runtime.mjs';
import { verifyReply } from './support/chat.mjs';
import { running, stopped, verifyStart, verifyHistory } from './support/agents.mjs';
import { describe, expect, it } from 'vitest';

const doc = JSON.parse(readFileSync(new URL('../../../../contract/e2e/product-cases.json', import.meta.url)));
const inventory = doc.groups.flatMap(group => group.sections.flatMap(section => section.cases));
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
  ],
  'F15.05': [
    'reset',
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
    'reset',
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

describe('product journeys on the installed package', () => {
  for (const [id, [script, ...checks]] of Object.entries(cases)) {
    it(`registers ${id} and its independent evidence`, () => {
      const row = inventory.find(c => c.id === id);
      expect(row.test).toBe(`gui/tests/acceptance/product/${script}.mjs`);
      expect(row.also).toEqual(checks);
    });
  }

  for (const script of new Set(Object.values(cases).map(([script]) => script))) {
    it(`runs ${script} and reports all unavailable checks without leaking user data`, () => {
      const selected = Object.entries(cases).filter(([, [file]]) => file === script);
      const request = { token: 'nonce', sha: 'a'.repeat(40), batch: 'local', cases: Object.fromEntries(
        selected.map(([id, [, ...also]]) => [id, ['action', 'outcome', 'recovery', ...also]])) };
      const root = mkdtempSync(join(tmpdir(), 'product-test-'));
      const output = join(root, 'report.json');
      try {
        const file = fileURLToPath(new URL(script + '.mjs', import.meta.url));
        const stdout = execFileSync(process.execPath, [file], {
          timeout: 15_000, encoding: 'utf8',
          env: { HOME: root, PATH: process.env.PATH, MOBE_PRODUCT_REQUEST: JSON.stringify(request),
            MOBE_PRODUCT_RESULTS: output },
        });
        expect(stdout).toBe('');
        expect(JSON.parse(readFileSync(output, 'utf8'))).toEqual({
          token: request.token, sha: request.sha, batch: request.batch,
          results: Object.fromEntries(selected.map(([id]) =>
            [id, Object.fromEntries(request.cases[id].map(key => [key, 'BLOCKED']))])),
        });
      } finally {
        rmSync(root, { recursive: true, force: true });
      }
    }, 20_000);
  }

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
