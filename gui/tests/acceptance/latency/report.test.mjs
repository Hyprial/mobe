import assert from 'node:assert/strict';
import { test } from 'vitest';
import { report } from './report.mjs';

const method = 'conversations.history';
const row = { phase: 'C.in', method, start: 100, headers: 108, sent: 80, dom: 110 };
const host = ['host', method, 98, 105, 1];
const spans = [host, ['refresh', null, 99, 100, 2], ['ipc', method, 101, 104, 2], ['handler', method, 102, 103, 3]];
function summarize(rows, trace) {
  return report(rows, trace.map(span => JSON.stringify(span)).join('\n'), {}, []);
}

test('allows small cross-clock skew without changing durations or attributing another worker’s refresh', () => {
  const trace = [...spans, ['refresh', null, 99, 100, 4], ['_fetch', null, 99, 100, 4]];
  const data = summarize([row], trace);
  assert.equal(data.groups['C.in.reuse'].missingBody, 1);
  assert.equal(data.samples[0].ms.fetchToHost, -2);
  assert.equal(data.samples[0].ms.total, 30);
});

test('rejects ambiguous, missing and reused host spans', () => {
  assert.throws(() => summarize([row], [...spans, host]), /ambiguous or missing host/);
  assert.throws(() => summarize([{ ...row, start: 130, headers: 138 }], spans), /ambiguous or missing host/);
  assert.throws(() => summarize([row, row], spans), /reused host/);
});
