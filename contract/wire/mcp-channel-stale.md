# MCP channel build skew (wire contract)

Status (2026-12-25, #2464): the daemon no longer answers the carrier hello
described here; see `../daemon-lifecycle/interactive-turn-refresh.md`. The
section "Harness start failure" is still in force.

A Claude interactive member keeps its stdio MCP channel process across a
mobe daemon upgrade.  That process compiles the tool schema it advertises (for
example whether `harness_send` has a required `summary`), so a long-lived
channel can be older than the daemon it talks to even when both report the
same `channelProtocolVersion`.  The Pi extension and the interactive Codex
carrier carry the same two version fields.

Since S9 (2026-12-09) every interactive agent is a daemon-started member and
its carrier reports only through the member relay.  The retired
self-registration methods (`session.register`, `session.refresh`,
`session.heartbeat`) and their additive `channelStale` answer key are gone;
see `docs/guides/migration-interactive-sessions-retired.md`.

## Carrier hello

Each carrier opens its report channel with the member-private
`agent.member.carrier.hello`, sending `channelBuildVersion` (its own process
build) and `channelProtocolVersion`.  The answer carries `ready`:

- `ready: true` exactly when both values equal the serving daemon's build and
  `CHANNEL_PROTOCOL_VERSION`;
- `ready: false` otherwise.  The daemon then refuses that producer's turn
  reports and turn refresh with `STALE_SESSION` ("Carrier handshake
  required") until a hello from a matching build.

`channelProtocolVersion` alone is not enough to detect this skew: protocol 2
predates `summary`.

## Tool calls

A Claude channel whose hello answered `ready: false` refuses its own tool
calls with `MCP_CHANNEL_STALE` rather than letting the old MCP schema fail at
the input edge (`SUMMARY_REQUIRED`).  The refusal body is
`{"code": "MCP_CHANNEL_STALE"}`; the remedy is restarting the Claude member.
The channel never restarts itself because that would terminate the
conversation.  The Pi extension and the Codex carrier
treat `ready: false` as a failed handshake and stop reporting.

## Status surfaces

`ps.interactiveSessions[]` is kept and is always `[]` (owner ruling F,
2026-12-09), so the former `channelBuildStale` flag and the doctor check
`mcp-channel-generation` (with `metrics.buildStale`) no longer report
anything.  The skew is visible only through the carrier's own refusal.

## Harness start failure

`HARNESS_START_FAILED` is the stable code for a harness start that the
lifecycle manager accepted but that refused or died during its own start
precondition.  The CLI reports it as `ok:false` and exits non-zero.  It is
distinct from `DAEMON_START_FAILED` (the daemon itself failed to start).

`agent.start` (and the daemon's internal start funnel that routines and
member restarts share) waits for `ready=true` or a recorded `last_error`,
whichever comes first, bounded by `START_FAILURE_OBSERVATION_SECONDS` (1
second).  A successful start returns as soon as readiness is observed, with no
unconditional one-second delay.  If the window expires with neither readiness
nor an error, `agent.start` answers `running: false`; it never claims that
the harness is ready.  Failures after the window remain visible through `ps`
and doctor.
