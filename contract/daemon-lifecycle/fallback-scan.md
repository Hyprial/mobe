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

For `pac-remote-outcomes`, only rows that were never attempted are counted, and
only if nothing explains them. A scan counts nothing when a daemon write
overlapped its read, another scan was already requested, a write with an uncertain
result (`PAC_GRAPH_PENDING`) opened the 1 s scans, or an earlier scan failed,
stopped, or left new rows behind. Rows from an earlier daemon run return with the
scan at start and are not counted.

The explanation covers the whole scan. An entry is therefore a real missed wake,
but a missed row found by the same scan as an explained one is not logged. A write
that ended before the scan and asked for none explains nothing.

`log.page` keeps its closed list of event names, so it shows this event as `other`.

Regression corpus:
`tests/daemon/pac/workflows/delivery/test_remote_outbox.py`.
