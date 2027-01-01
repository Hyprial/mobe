// @vitest-environment node
import { readFileSync } from 'node:fs';
import { describe, expect, it, vi } from 'vitest';
import { evaluate } from './support/runtime.mjs';
import { checkJourneys } from './support/registration.mjs';

describe('#3179 product coverage', () => {
  checkJourneys({
    'F15.01': ['first-assistant', 'cancel'],
    'F15.02': ['assistant-answer', 'reverse'],
    'F16.01': ['access-list', 'failure'],
    'F16.02': ['access-login', 'cancel'],
    'F16.03': ['access-key', 'redaction', 'usable'],
    'F16.06': ['access-remove', 'cancel'],
    'F16.07': ['missing-tool', 'cancel'],
    'F16.10': ['custom-upstream', 'invalid'],
    'F17.04': ['agent-model', 'cancel', 'stale'],
    'F17.10': ['adapter-member', 'occupied', 'cancel'],
    'F17.11': ['cell-edges', 'duplicate'],
  });
});

it('F17.10 runs occupied, cancel, unbind, rebind and reopen through the registered steps', async () => {
  const inventory = JSON.parse(readFileSync(new URL('../../../../contract/e2e/product-cases.json', import.meta.url)));
  const row = inventory.groups.flatMap(group => group.sections.flatMap(section => section.cases))
    .find(item => item.id === 'F17.10');
  const request = { cases: { 'F17.10': ['action', 'outcome', 'recovery', ...row.also] } };
  const calls = [];
  const name = 'e2e007-fake-lark-1';
  const bound = { members: [{ ref: name, role: 'adapter' }], params: { 'cell.members': { [name]: { adapter: name } } } };
  const empty = { members: [], params: {} };
  const control = async () => calls.length === 1 ? empty : bound;
  const page = { click: async () => {}, waitFor: async () => {}, reload: async () => {},
    first: () => page, getByText: () => page, getByRole: () => page, count: async () => (await control()).members.length };
  let report;
  vi.doMock('./support/runtime.mjs', () => ({
    run: async handlers => { report = await evaluate(request, handlers); },
    fixtureFor: () => ({}),
  }));
  vi.doMock('./edit-journey.mjs', () => ({
    fixture: async (_, body) => body({ control, views: [{ page, calls }] }),
    edit: async () => page,
    publish: async () => {
      calls.push({ method: 'agent.cell.update' });
      return control();
    },
  }));
  try {
    await import('./adapter-member.mjs');
    expect(calls).toHaveLength(2);
    expect(Object.values(report.results['F17.10'])).toEqual(Array(5).fill('PASS'));
  } finally {
    vi.doUnmock('./support/runtime.mjs');
    vi.doUnmock('./edit-journey.mjs');
  }
});

it.each([
  ['late receipt', 'PASS', 'PASS'],
  ['unknown publication', 'FAIL', 'BLOCKED'],
  ['wrong member', 'FAIL', 'BLOCKED'],
  ['stale revision', 'FAIL', 'BLOCKED'],
  ['wrong model', 'FAIL', 'BLOCKED'],
  ['wrong operation', 'FAIL', 'BLOCKED'],
  ['duplicate', 'FAIL', 'BLOCKED'],
  ['mismatched readback', 'FAIL', 'BLOCKED'],
  ['editor fails to reopen', 'PASS', 'FAIL'],
])(
  'F17.04 verifies the save before reopening with %s', async (scenario, outcome, recovery) => {
    const calls = [];
    const before = { agentId: 'agent', member: 'lead', cell: { cellId: 'cell', revision: 2 }, binding: null };
    const refreshed = { ...before, cell: { ...before.cell, revision: 3 } };
    const configuration = { harness: 'pi', model: 'mobe-e2e-local/e2e-model' };
    const saved = { ...before, cell: { cellId: 'cell', revision: 4, intentMatches: true },
      binding: { bindingRef: 'ref', bindingRevision: 1, configuration: { ...configuration, schemaVersion: 2 } } };
    const params = { name: 'agent', member: 'lead', expectedCellRevision: 3, expectedBindingRevision: 0,
      operationId: 'save', configuration };
    const result = { ...saved, ok: true, cleanupPending: false, operation: { operationId: 'save', phase: 'finalized',
      expectedCellRevision: 3, expectedBindingRevision: 0, resultBindingRevision: 1 } };
    if (scenario === 'wrong member') params.member = 'other';
    if (scenario === 'stale revision') params.expectedCellRevision = 2;
    if (scenario === 'wrong model') params.configuration = { ...configuration, model: 'other' };
    if (scenario === 'wrong operation') result.operation.operationId = 'other';
    let status = before;
    let publishes = 0;
    let reopens = 0;
    let confirmed = false;
    const evidence = [];
    let report;
    const control = async op => {
      if (op === 'advance-revision') { status = refreshed; return 3; }
      if (op === 'model' && status === saved && !reopens) {
        evidence.push(confirmed ? 'confirmed readback' : 'premature readback');
        if (scenario === 'mismatched readback') {
          return { ...saved, binding: { ...saved.binding, bindingRevision: 2 } };
        }
      }
      return status;
    };
    const publish = () => {
      if (++publishes === 1) return;
      status = saved;
      const call = { method: 'agent.model.configure', params };
      calls.push(call);
      if (scenario === 'duplicate') calls.push(call);
      const respond = () => { call.answer = { ok: true, result }; };
      if (scenario === 'late receipt') setTimeout(respond, 15);
      else respond();
    };
    const locator = name => ({
      first() { return this; }, last() { return this; }, or() { return this; },
      filter: ({ hasText }) => locator(hasText),
      getByRole: (_, options) => locator(options?.name), getByText: text => locator(text),
      waitFor: async () => {}, innerText: async () => 'e2e-model',
      click: async () => { if (name === '发布') publish(); },
      isVisible: async () => {
        if (name === '发布结果未知') return scenario === 'unknown publication';
        if (name === '已发布 · cell 版本 r4') confirmed = !!calls[0]?.answer && scenario !== 'unknown publication';
        return name === '已发布 · cell 版本 r4' && confirmed;
      },
    });
    const page = { ...locator(), reload: async () => { reopens++; expect(confirmed).toBe(true); } };
    vi.resetModules();
    vi.doMock('./support/runtime.mjs', async () => ({
      ...await vi.importActual('./support/runtime.mjs'),
      run: async handlers => {
        report = await evaluate({ cases: { 'F17.04': ['action', 'cancel', 'stale', 'outcome', 'recovery'] } }, handlers);
      },
    }));
    vi.doMock('./edit-journey.mjs', async () => ({
      ...await vi.importActual('./edit-journey.mjs'),
      fixture: async (_, body) => body({ control, views: [{ page, calls }] }),
      edit: async () => {
        if (reopens && scenario === 'editor fails to reopen') {
          evidence.push('editor failed');
          throw new Error('Unable to load the editor after reload');
        }
        return page;
      },
    }));
    try {
      await import('./agent-model.mjs');
      expect(report.results['F17.04']).toEqual({ action: 'PASS', cancel: 'PASS', stale: 'PASS', outcome, recovery });
      expect(reopens).toBe(outcome === 'PASS' ? 1 : 0);
      if (scenario === 'mismatched readback') expect(evidence).toEqual(['confirmed readback']);
      if (scenario === 'editor fails to reopen') expect(evidence).toEqual(['confirmed readback', 'editor failed']);
    } finally {
      vi.doUnmock('./support/runtime.mjs');
      vi.doUnmock('./edit-journey.mjs');
      vi.resetModules();
    }
  },
);
