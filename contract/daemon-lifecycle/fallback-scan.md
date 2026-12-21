# Fallback scans of event-driven loops

Some daemon loops that wait for events also keep a periodic fallback scan. It
catches rows written by another process, or by a daemon path that announced
nothing. A row that such a scan finds, and that no event announced, is logged.
This makes a missed wake visible instead of hiding it behind the scan.

## Structured daemon log event

This is a log event, not a HookBus subscription or a delivery wire frame.

| Event | Level | Component | Fields | Cadence |
| --- | --- | --- | --- | --- |
| `fallback_scan.rows_found` | info | `pac` | `loop`, `rows`, `total` | Once per fallback scan that finds at least one unannounced row; nothing is logged otherwise |

- `rows` is the number of unannounced rows this scan found.
- `total` is the running sum of `rows` for that loop since the daemon started.

| `loop` | Rows | Scan period | Meaning of an entry |
| --- | --- | --- | --- |
| `pac-remote-outcomes` | `remote_workflow_outbox` | 30 s; 1 s while a row waits for an unreachable peer, and for 30 scans after a write whose result is uncertain | Not expected: every known writer runs in the daemon and announces its rows |
| `pac-graph-delivery` | `notifications` | 1 s | Expected after `mobe workflow notify resend` or `mobe workflow flag reset` run without a worker session; otherwise a daemon write was not announced |

`pac-graph-delivery` is reserved here and is not emitted yet (#1658).

For `pac-remote-outcomes`, retries are not counted: a row that was already
attempted, rows left by an earlier daemon run or found after a restart of the
owning actor, rows left behind by a failed or full scan, and rows found during the 1 s scans
after a write whose result is uncertain (`PAC_GRAPH_PENDING`). A scan that overlaps
a daemon write is not counted either.

`log.page` keeps its closed list of event names, so it shows this event as `other`.

Regression corpus:
`tests/daemon/pac/workflows/delivery/test_remote_outbox.py`.
