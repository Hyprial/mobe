import assert from 'node:assert/strict';

function quantiles(samples) {
  const values = samples.filter(Number.isFinite).sort((a, b) => a - b);
  const n = values.length;
  if (!n) return { n };
  const round = v => Math.round(v * 100) / 100;
  return { n, p50: round((values[Math.floor((n - 1) / 2)] + values[Math.floor(n / 2)]) / 2),
    p95: round(values[Math.ceil(n * 0.95) - 1]) };
}

const clockToleranceMs = 5;

function sample(row, spans, usedHosts) {
  const { method, click, dom, pending, sent, receipt, notice, start, headers, end, previous } = row;
  const one = (stage, scope, name = null, required = true, thread = undefined) => {
    const matches = spans.filter(([s, m, a, b, worker]) => s === stage && m === name && a >= scope[2] && b <= scope[3]
      && (thread === undefined || thread === worker));
    if (!required && !matches.length) return null;
    assert.equal(matches.length, 1, `ambiguous or missing ${stage} for ${method}`);
    return matches[0];
  };
  const delta = (a, b) => Number.isFinite(a) && Number.isFinite(b) ? b - a : null;
  const duration = span => span ? span[3] - span[2] : null;
  const host = one('host', [null, null, start - clockToleranceMs, headers + clockToleranceMs], method);
  assert.ok(!usedHosts.has(host), `reused host for ${method}`);
  usedHosts.add(host);
  const ipc = one('ipc', host, method);
  const handler = one('handler', ipc, method);
  const refresh = one('refresh', [null, null, host[2], ipc[2]], null, true, ipc[4]);
  const fetch = one('_fetch', refresh, null, false, ipc[4]);
  const snapshot = fetch && one('_snapshot', fetch, null, false, ipc[4]);
  const catalogIpc = fetch && one('ipc', fetch, 'daemon.catalog', false, ipc[4]);
  const catalog = catalogIpc && one('handler', catalogIpc, 'daemon.catalog', false);
  const view = fetch && one('build_view', fetch, null, false, ipc[4]);
  const append = one('append', handler, null, false);
  return { phase: row.phase, refetched: !!fetch, protocol: row.protocol, notices: row.notices,
    ms: { clickToPending: delta(click, pending), clickToFetch: delta(click, start),
      previousReadToSend: delta(previous, sent), sendToReceipt: delta(sent, receipt),
      receiptToEvent: delta(receipt, notice), eventToFetch: delta(notice, start), receiptToFetch: delta(receipt, start),
      fetchToHost: delta(start, host[2]), hostToIpc: delta(host[2], ipc[2]), ipcToHandler: delta(ipc[2], handler[2]),
      refresh: duration(refresh), catalogFetch: duration(fetch), snapshot: duration(snapshot), catalogHandler: duration(catalog),
      buildView: duration(view), ipc: duration(ipc), handler: duration(handler), append: duration(append),
      handlerToIpcReturn: delta(handler[3], ipc[3]), ipcReturnToHostEnd: delta(ipc[3], host[3]),
      hostEndToBody: delta(host[3], end), fetchToHeaders: delta(start, headers), fetchToBody: delta(start, end),
      connect: row.connect, bodyToDom: delta(end, dom), fetchToDom: delta(start, dom), total: delta(click ?? sent, dom) } };
}

export function report(rows, trace, idle, intervals) {
  const spans = trace.trim().split('\n').map(line => JSON.parse(line));
  const usedHosts = new Set();
  const samples = rows.map(row => sample(row, spans, usedHosts));
  const groups = {};
  for (const phase of new Set(samples.map(r => r.phase))) {
    const all = samples.filter(r => r.phase === phase);
    for (const [tag, set] of [['all', all], ['refetch', all.filter(r => r.refetched)], ['reuse', all.filter(r => !r.refetched)]]) {
      if (!set.length) continue;
      const metrics = Object.fromEntries(Object.keys(set[0].ms).map(k => [k, quantiles(set.map(r => r.ms[k]))]));
      groups[`${phase}.${tag}`] = { n: set.length, missingBody: set.length - metrics.fetchToBody.n, ...metrics };
    }
  }
  return { idle, afterIntervals: intervals.map(quantiles), groups, samples };
}
