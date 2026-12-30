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
