# hc-only inventory (evidence)

Base: origin/dev `61b870b6716a488acb8e27cbfc0ff28b0a55bb32`. Lines are physical lines (newline count). JEV = Python worker with no TUI, classified separately. Figures are gross: they do not include the new hc send/status code.

## Totals (files/lines per verdict)

| Folder | files | lines | DELETE | SHRINK | UNSURE | KEEP | JEV | SHRINK removes | removed (DELETE+SHRINK) | removed if UNSURE also all go | of remaining, only for jev |
|---|---|---|---|---|---|---|---|---|---|---|---|
| edge/adapters/harness | 61 | 18970 | 22f/9338 | 7f/2880 | 9f/2113 | 20f/3096 | 3f/1543 | 1648 | 10986 | 13099 | 0 |
| runtime/harness | 56 | 15240 | 17f/4697 | 11f/3748 | 2f/281 | 26f/6514 | 0f/0 | 782 | 5479 | 5760 | 369 |
| app/terminals | 22 | 3663 | 3f/649 | 4f/677 | 0f/0 | 15f/2337 | 0f/0 | 94 | 743 | 743 | 0 |
| edge/api/mcp | 14 | 4017 | 6f/2419 | 4f/1067 | 0f/0 | 4f/531 | 0f/0 | 139 | 2558 | 2558 | 0 |
| outside the four | 4 | 769 | 4f/769 | 0f/0 | 0f/0 | 0f/0 | 0f/0 | 0 | 769 | 769 | 0 |
| TOTAL | 157 | 42659 | 52f/17872 | 26f/8372 | 11f/2394 | 65f/12478 | 3f/1543 | 2663 | 20535 | 22929 | 369 |

Coverage check: 153 tracked source files in the four folders + 4 outside = 157; table rows 157; missing 0, extra 0, duplicates impossible (asserted on insert); per-folder rows 4+22+61+14+56 = 157. Non-source files skipped: 0 []. Line sum of rows 42659 = independent blob sum 42659.

UNSURE lines are excluded from "removed" and shown separately.

## Per-file table

| Path (under src/mobe/) | lines | verdict | stays | basis | note |
|---|---|---|---|---|---|
| core/app/inbox_watch.py | 43 | DELETE | 0 |  | re-export of the carrier poll state machine |
| core/app/terminals/__init__.py | 75 | KEEP | 75 |  | hc client / supervisor / pinned hc binary |
| core/app/terminals/acquisition/__init__.py | 23 | KEEP | 23 |  | hc client / supervisor / pinned hc binary |
| core/app/terminals/acquisition/download.py | 160 | KEEP | 160 |  | hc client / supervisor / pinned hc binary |
| core/app/terminals/acquisition/extract.py | 295 | KEEP | 295 |  | hc client / supervisor / pinned hc binary |
| core/app/terminals/acquisition/lock.py | 134 | KEEP | 134 |  | hc client / supervisor / pinned hc binary |
| core/app/terminals/carrier/__init__.py | 239 | DELETE | 0 |  | private relay the in-harness reporter calls; hc status replaces it (kept function, deleted home: run facts, open-turn set) |
| core/app/terminals/client/__init__.py | 36 | KEEP | 36 |  | hc client / supervisor / pinned hc binary |
| core/app/terminals/client/events.py | 149 | KEEP | 149 |  | hc client / supervisor / pinned hc binary |
| core/app/terminals/client/protocol.py | 250 | KEEP | 250 |  | hc client / supervisor / pinned hc binary |
| core/app/terminals/client/rpc.py | 262 | KEEP | 262 |  | hc client / supervisor / pinned hc binary |
| core/app/terminals/connector/__init__.py | 228 | SHRINK | 196 | AST | stays: launch/adopt/stop, digest, peer ownership; goes: codex pair branch, relay open_turns |
| core/app/terminals/connector/codex.py | 339 | DELETE | 0 |  | app-server + TUI pair + daemon carrier |
| core/app/terminals/connector/prepare.py | 90 | SHRINK | 65 | estimate | stays: claude/pi launch args, skills, plugins, gateway env; goes: pi carrier.json/report token; codex+agy branches must be added |
| core/app/terminals/connector/process.py | 155 | SHRINK | 137 | AST | stays: terminal identity, liveness, stop, status read; goes: relay and binding confirmation; liveness/read_run_facts/_release call the relay and need rewriting |
| core/app/terminals/hc-lock.json | 31 | KEEP | 31 |  | hc client / supervisor / pinned hc binary |
| core/app/terminals/members.py | 204 | SHRINK | 185 | estimate | stays: supervisor composition, launch rows, attach/viewer; goes: paired-codex branches |
| core/app/terminals/supervisor/__init__.py | 27 | KEEP | 27 |  | hc client / supervisor / pinned hc binary |
| core/app/terminals/supervisor/environment.py | 119 | KEEP | 119 |  | hc client / supervisor / pinned hc binary |
| core/app/terminals/supervisor/naming.py | 88 | KEEP | 88 |  | hc client / supervisor / pinned hc binary |
| core/app/terminals/supervisor/observations.py | 41 | KEEP | 41 |  | hc client / supervisor / pinned hc binary |
| core/app/terminals/supervisor/pair.py | 71 | DELETE | 0 |  | observes the app-server/viewer pair only |
| core/app/terminals/supervisor/supervisor.py | 647 | KEEP | 647 |  | hc client / supervisor / pinned hc binary |
| core/app/turn_pulse.py | 59 | DELETE | 0 |  | Claude Stop-hook turn pulse for the channel |
| core/edge/adapters/harness/agent_sdk/__init__.py | 933 | DELETE | 0 |  | headless SDK client and isolated-uv download; its launch auth validation (72 lines) is lost unless moved |
| core/edge/adapters/harness/agent_sdk/_agent_sdk_worker.py | 701 | DELETE | 0 |  | SDK JSONL worker |
| core/edge/adapters/harness/agent_sdk/authority_model.py | 45 | KEEP | 45 |  | policy digest imported by domain/cells/reconcile/policy.py (move out of this folder) |
| core/edge/adapters/harness/agent_sdk/readiness.py | 30 | DELETE | 0 |  | SDK start-wait observation |
| core/edge/adapters/harness/agy/__init__.py | 35 | SHRINK | 8 | estimate | package docstring/exports only |
| core/edge/adapters/harness/agy/acp_client.py | 655 | DELETE | 0 |  | ACP stdio protocol/driver |
| core/edge/adapters/harness/agy/native_env.py | 107 | KEEP | 107 |  | OAuth token projection into agent home |
| core/edge/adapters/harness/agy/process.py | 219 | DELETE | 0 |  | ACP stdio protocol/driver |
| core/edge/adapters/harness/agy/projection.py | 349 | UNSURE | ? |  | mixed ACP session config and launch argv/MCP/provider checks; decided by whether agy has an hc-hostable TUI (no interactive connector today) |
| core/edge/adapters/harness/agy/protocol.py | 436 | DELETE | 0 |  | ACP stdio protocol/driver |
| core/edge/adapters/harness/claude/__init__.py | 5 | KEEP | 5 |  | launch / model projection / agent home |
| core/edge/adapters/harness/claude/gateway.py | 24 | KEEP | 24 |  | launch / model projection / agent home |
| core/edge/adapters/harness/claude/interface.py | 7 | KEEP | 7 |  | launch / model projection / agent home |
| core/edge/adapters/harness/claude/runtime.py | 559 | KEEP | 559 |  | launch / model projection / agent home |
| core/edge/adapters/harness/claude/terminal.py | 185 | SHRINK | 135 | estimate | stays: argv, resume, permissions settings, MCP config; goes: development channel flags, channel prompt, recover/turn-pulse hooks, member relay args |
| core/edge/adapters/harness/codex/__init__.py | 101 | SHRINK | 35 | estimate | re-export facade; mostly exports deleted symbols |
| core/edge/adapters/harness/codex/app_server.py | 915 | SHRINK | 84 | AST+hdr | stays: interactive_channel_config_args (-c MCP mount), full_access_args, _option_values; goes: app-server class and thread params |
| core/edge/adapters/harness/codex/carrier.py | 824 | DELETE | 0 |  | app-server RPC client, carrier, settlement |
| core/edge/adapters/harness/codex/client.py | 920 | DELETE | 0 |  | app-server RPC client, carrier, settlement |
| core/edge/adapters/harness/codex/interface/__init__.py | 106 | SHRINK | 70 | estimate | stays: one TUI argv + env; goes: app-server argv, member client, socket |
| core/edge/adapters/harness/codex/interface/member.py | 137 | DELETE | 0 |  | app-server RPC client, carrier, settlement |
| core/edge/adapters/harness/codex/launch/__init__.py | 18 | KEEP | 18 |  | launch args / gateway |
| core/edge/adapters/harness/codex/launch/gateway.py | 28 | KEEP | 28 |  | launch args / gateway |
| core/edge/adapters/harness/codex/launch/inputs.py | 193 | KEEP | 193 |  | launch args / gateway |
| core/edge/adapters/harness/codex/launch/validation.py | 582 | UNSURE | ? |  | validates app-server config/read receipts before a thread starts; decided by whether an equivalent pre-launch check is required without app-server |
| core/edge/adapters/harness/codex/native_env.py | 846 | SHRINK | 669 | AST | stays: home projection, credentials, git writable roots; goes: thread config, server-request approval handling, turn parsing |
| core/edge/adapters/harness/codex/observation/__init__.py | 90 | DELETE | 0 |  | app-server RPC client, carrier, settlement |
| core/edge/adapters/harness/codex/observation/member.py | 85 | DELETE | 0 |  | app-server RPC client, carrier, settlement |
| core/edge/adapters/harness/codex/observation/submissions.py | 130 | DELETE | 0 |  | app-server RPC client, carrier, settlement |
| core/edge/adapters/harness/codex/observation/whole_session.py | 360 | DELETE | 0 |  | app-server RPC client, carrier, settlement |
| core/edge/adapters/harness/codex/process.py | 692 | SHRINK | 231 | AST+hdr | stays: executable resolution (npm shim etc.); goes: RPC errors, progress mapping, process-group spawn, steer |
| core/edge/adapters/harness/codex/projection/__init__.py | 22 | KEEP | 22 |  | config projection / version / resume model |
| core/edge/adapters/harness/codex/projection/config.py | 159 | KEEP | 159 |  | config projection / version / resume model |
| core/edge/adapters/harness/codex/projection/errors.py | 7 | KEEP | 7 |  | config projection / version / resume model |
| core/edge/adapters/harness/codex/projection/files.py | 185 | KEEP | 185 |  | config projection / version / resume model |
| core/edge/adapters/harness/codex/projection/version.py | 35 | KEEP | 35 |  | config projection / version / resume model |
| core/edge/adapters/harness/codex/settlement.py | 649 | DELETE | 0 |  | app-server RPC client, carrier, settlement |
| core/edge/adapters/harness/codex/transport/__init__.py | 15 | DELETE | 0 |  | app-server RPC client, carrier, settlement |
| core/edge/adapters/harness/codex/transport/connection.py | 308 | DELETE | 0 |  | app-server RPC client, carrier, settlement |
| core/edge/adapters/harness/pi/__init__.py | 7 | KEEP | 7 |  | launch / session-id / loader |
| core/edge/adapters/harness/pi/bindings/__init__.py | 117 | UNSURE | ? |  | key-model binding; interactive launch refuses it today; decided by whether key connections are supported in the TUI |
| core/edge/adapters/harness/pi/bindings/errors.py | 50 | UNSURE | ? |  | key-model binding; interactive launch refuses it today; decided by whether key connections are supported in the TUI |
| core/edge/adapters/harness/pi/bindings/launch.py | 66 | UNSURE | ? |  | key-model binding; interactive launch refuses it today; decided by whether key connections are supported in the TUI |
| core/edge/adapters/harness/pi/interface/__init__.py | 49 | KEEP | 49 |  | launch / session-id / loader |
| core/edge/adapters/harness/pi/interface/gateway.py | 19 | KEEP | 19 |  | launch / session-id / loader |
| core/edge/adapters/harness/pi/loader.py | 934 | KEEP | 934 |  | launch / session-id / loader |
| core/edge/adapters/harness/pi/messages.py | 284 | DELETE | 0 |  | RPC headless client/events |
| core/edge/adapters/harness/pi/resources/pi_controlled_loader.mjs | 666 | KEEP | 666 |  | launch / session-id / loader |
| core/edge/adapters/harness/pi/resources/pi_daemon_ipc.ts | 224 | UNSURE | ? |  | Pi has no MCP: lean KEEP; decided by tool extension vs CLI for replies |
| core/edge/adapters/harness/pi/resources/pi_harness_attach.ts | 798 | DELETE | 0 |  | in-harness carrier extension |
| core/edge/adapters/harness/pi/resources/pi_inbox_watch.ts | 492 | DELETE | 0 |  | carrier poll state machine |
| core/edge/adapters/harness/pi/resources/pi_local_ipc.ts | 65 | UNSURE | ? |  | Pi has no MCP: lean KEEP; decided by tool extension vs CLI for replies |
| core/edge/adapters/harness/pi/resources/pi_mobe.ts | 335 | UNSURE | ? |  | Pi has no MCP: lean KEEP; decided by tool extension vs CLI for replies |
| core/edge/adapters/harness/pi/resources/pi_model_binding.mjs | 325 | UNSURE | ? |  | key-model binding; interactive launch refuses it today; decided by whether key connections are supported in the TUI |
| core/edge/adapters/harness/pi/rpc_client.py | 940 | DELETE | 0 |  | RPC headless client/events |
| core/edge/adapters/harness/pi/rpc_process.py | 241 | DELETE | 0 |  | RPC headless client/events |
| core/edge/adapters/harness/pi/session.py | 27 | KEEP | 27 |  | launch / session-id / loader |
| core/edge/adapters/harness/pi/stderr_warnings.py | 91 | DELETE | 0 |  | RPC headless client/events |
| core/edge/adapters/harness/python_worker/__init__.py | 908 | JEV | 908 |  | no TUI; stays as its own JSONL worker |
| core/edge/adapters/harness/python_worker/_python_worker.py | 575 | JEV | 575 |  | no TUI; stays as its own JSONL worker |
| core/edge/adapters/harness/python_worker/binding.py | 60 | JEV | 60 |  | no TUI; stays as its own JSONL worker |
| core/edge/api/mcp/__init__.py | 74 | SHRINK | 35 | estimate | re-exports |
| core/edge/api/mcp/api.py | 50 | KEEP | 50 |  | normal MCP tools / daemon proxy |
| core/edge/api/mcp/channel/__init__.py | 57 | SHRINK | 15 | estimate | ownership re-export only |
| core/edge/api/mcp/channel/adapter.py | 805 | DELETE | 0 |  | Claude development channel |
| core/edge/api/mcp/channel/loops.py | 413 | DELETE | 0 |  | Claude development channel |
| core/edge/api/mcp/channel/member.py | 33 | DELETE | 0 |  | Claude development channel |
| core/edge/api/mcp/channel/notifier.py | 201 | DELETE | 0 |  | Claude development channel |
| core/edge/api/mcp/channel/ownership.py | 327 | KEEP | 327 |  | process identity used by home_guard, orphan_processes, api facade (move out) |
| core/edge/api/mcp/channel/session.py | 225 | DELETE | 0 |  | Claude development channel |
| core/edge/api/mcp/entry.py | 201 | SHRINK | 152 | AST | stays: agent-channel; goes: claude-channel and recover |
| core/edge/api/mcp/proxy.py | 52 | KEEP | 52 |  | normal MCP tools / daemon proxy |
| core/edge/api/mcp/server.py | 735 | SHRINK | 726 | AST | drop create_channel_mcp_server; create_mcp_server also takes a channel_adapter that must be removed (not subtracted) |
| core/edge/api/mcp/unix.py | 102 | KEEP | 102 |  | normal MCP tools / daemon proxy |
| core/edge/api/mcp/wake.py | 742 | DELETE | 0 |  | only importer is the channel adapter |
| core/edge/api/request_catalog/agent/member/__init__.py | 170 | DELETE | 0 |  | agent.member.* report methods, called only by the member relay |
| core/runtime/harness/__init__.py | 120 | SHRINK | 75 | estimate | lazy exports |
| core/runtime/harness/actor/__init__.py | 46 | KEEP | 46 |  | generic scheduling / lifecycle |
| core/runtime/harness/actor/actor.py | 852 | SHRINK | 835 | estimate | drop steer/progress routing |
| core/runtime/harness/actor/behaviors/__init__.py | 1 | KEEP | 1 |  | generic scheduling / lifecycle |
| core/runtime/harness/actor/behaviors/delivery/__init__.py | 816 | KEEP | 816 |  | result claim/drain/progress are still used by jev; stop/start completions are generic (jev-only: 236) |
| core/runtime/harness/actor/behaviors/delivery/gate.py | 251 | SHRINK | 168 | AST | drop _on_steer; dispatch gate stays for jev and as the admission point for a send (jev-only: 102) |
| core/runtime/harness/actor/behaviors/desired.py | 735 | KEEP | 735 |  | generic scheduling / lifecycle |
| core/runtime/harness/actor/behaviors/incarnation.py | 62 | KEEP | 62 |  | generic scheduling / lifecycle |
| core/runtime/harness/actor/behaviors/lifecycle.py | 797 | KEEP | 797 |  | generic scheduling / lifecycle |
| core/runtime/harness/actor/behaviors/process_events.py | 914 | KEEP | 914 |  | generic scheduling / lifecycle |
| core/runtime/harness/actor/behaviors/reconcile.py | 655 | KEEP | 655 |  | generic scheduling / lifecycle |
| core/runtime/harness/actor/contracts.py | 756 | KEEP | 756 |  | records and projections (jev-only: 15) |
| core/runtime/harness/actor/facade.py | 497 | SHRINK | 483 | AST | drop steer (jev-only: 16) |
| core/runtime/harness/actor/io_port.py | 672 | KEEP | 672 |  | generic scheduling / lifecycle |
| core/runtime/harness/capabilities.py | 329 | SHRINK | 230 | estimate | one row per harness instead of (harness, headless) |
| core/runtime/harness/carrier/__init__.py | 0 | DELETE | 0 |  | Codex carrier store/recovery/runtime and shared carrier contract |
| core/runtime/harness/carrier/codex_carrier_store.py | 529 | DELETE | 0 |  | Codex carrier store/recovery/runtime and shared carrier contract |
| core/runtime/harness/carrier/codex_carrier_support.py | 146 | DELETE | 0 |  | Codex carrier store/recovery/runtime and shared carrier contract |
| core/runtime/harness/carrier/codex_recovery.py | 308 | DELETE | 0 |  | Codex carrier store/recovery/runtime and shared carrier contract |
| core/runtime/harness/carrier/contract.py | 152 | DELETE | 0 |  | Codex carrier store/recovery/runtime and shared carrier contract |
| core/runtime/harness/carrier/interactive_carrier_runtime.py | 682 | DELETE | 0 |  | Codex carrier store/recovery/runtime and shared carrier contract |
| core/runtime/harness/model_provider.py | 81 | KEEP | 81 |  | model provider selection |
| core/runtime/harness/probe.py | 206 | KEEP | 206 |  | one-shot capability probe, not a connection |
| core/runtime/harness/protocol/__init__.py | 0 | KEEP | 0 |  | shim / diagnostics |
| core/runtime/harness/protocol/common.py | 23 | KEEP | 23 |  | shim / diagnostics |
| core/runtime/harness/runtime/__init__.py | 0 | KEEP | 0 |  | shim / diagnostics |
| core/runtime/harness/runtime/_launch_cleanup.py | 23 | KEEP | 23 |  | launch cleanup, env admission, restore grant |
| core/runtime/harness/runtime/interactive_env.py | 63 | KEEP | 63 |  | launch cleanup, env admission, restore grant |
| core/runtime/harness/runtime/launcher.py | 561 | SHRINK | 374 | AST | stays: interactive start, env/channel composition, jev start; goes: four headless factories |
| core/runtime/harness/runtime/native_auth.py | 33 | UNSURE | ? |  | confirms native-auth import on a successful streaming turn; decided by whether hc done status may count as that proof |
| core/runtime/harness/runtime/observation.py | 64 | KEEP | 64 |  | launch cleanup, env admission, restore grant |
| core/runtime/harness/runtime/ports.py | 735 | SHRINK | 714 | AST | drop steer command/reply |
| core/runtime/harness/streaming/__init__.py | 35 | DELETE | 0 |  | SequentialTurnProcess base of the four headless drivers only |
| core/runtime/harness/streaming/base.py | 9 | DELETE | 0 |  | SequentialTurnProcess base of the four headless drivers only |
| core/runtime/harness/streaming/failure.py | 214 | DELETE | 0 |  | SequentialTurnProcess base of the four headless drivers only |
| core/runtime/harness/streaming/process.py | 998 | DELETE | 0 |  | SequentialTurnProcess base of the four headless drivers only |
| core/runtime/harness/streaming/protocol.py | 77 | DELETE | 0 |  | SequentialTurnProcess base of the four headless drivers only |
| core/runtime/harness/streaming/turn_io.py | 455 | DELETE | 0 |  | SequentialTurnProcess base of the four headless drivers only |
| core/runtime/harness/terminal/__init__.py | 1 | KEEP | 1 |  | package |
| core/runtime/harness/terminal/carrier.py | 195 | SHRINK | 37 | AST+hdr | stays: MemberCarrierBinding (process identity, used by connector/process.py); goes: MemberCarrierReports (kept function, deleted home: run ledger) |
| core/runtime/harness/terminal/recovery.py | 58 | KEEP | 58 |  | restore policy |
| core/runtime/harness/turn_delivery/__init__.py | 17 | SHRINK | 12 | estimate | drop turn re-exports |
| core/runtime/harness/turn_delivery/channel/__init__.py | 13 | SHRINK | 10 | estimate | drop relay export if relay goes |
| core/runtime/harness/turn_delivery/channel/templates.py | 83 | KEEP | 83 |  | worker MCP identity and tool policy |
| core/runtime/harness/turn_delivery/channel/templates/managed-worker.json | 25 | KEEP | 25 |  | worker MCP identity and tool policy |
| core/runtime/harness/turn_delivery/channel/worker_channel.py | 75 | KEEP | 75 |  | worker MCP identity and tool policy |
| core/runtime/harness/turn_delivery/channel/worker_relay.py | 248 | UNSURE | ? |  | BoundWorkerRelay is constructed only by tests on dev; decided by whether sandboxed members need a host relay |
| core/runtime/harness/turn_delivery/protocol.py | 111 | KEEP | 111 |  | hook exchange through the inbox |
| core/runtime/harness/turn_delivery/service.py | 240 | KEEP | 240 |  | hook exchange through the inbox |
| core/runtime/harness/turn_delivery/turn/__init__.py | 41 | DELETE | 0 |  | TurnRuntime pump; only consumer is streaming/process.py |
| core/runtime/harness/turn_delivery/turn/observation.py | 27 | DELETE | 0 |  | TurnRuntime pump; only consumer is streaming/process.py |
| core/runtime/harness/turn_delivery/turn/turn_ports.py | 178 | SHRINK | 28 | AST+hdr | stays: TurnDeliveryProjection, used by app/hooks/service.py |
| core/runtime/harness/turn_delivery/turn/turn_runtime.py | 1000 | DELETE | 0 |  | TurnRuntime pump; only consumer is streaming/process.py |
| core/runtime/harness/turn_ports.py | 18 | DELETE | 0 |  | shim of the above |
| core/runtime/harness/worker_channel.py | 7 | KEEP | 7 |  | shim used by launcher and transport |
| core/runtime/harness/worker_relay.py | 6 | DELETE | 0 |  | shim with no importer |
| core/runtime/ports/inbox_watch/__init__.py | 497 | DELETE | 0 |  | poll state machine used only by channel, Codex carrier, Pi attach |

## Matching tests

Imports are resolved through package re-exports.

| Import bucket (tests/**/*.py) | files | lines |
|---|---|---|
| A: imports DELETE modules, no KEEP/SHRINK/UNSURE/JEV scoped module | 47 | 12772 |
| B: imports DELETE and surviving modules (mixed) | 83 | 32770 |
| C: imports SHRINK/UNSURE only (may need edits) | 130 | 41466 |

Subject directories (all .py, recursive):

| directory | files | lines |
|---|---|---|
| tests/daemon/harnesses | 224 | 46296 |
| tests/daemon/channels/mcp | 26 | 6313 |
| tests/daemon/channels/adapters | 7 | 1626 |
| tests/daemon/terminals | 19 | 2039 |
| tests/daemon/inbox_watch | 3 | 291 |
| tests/daemon/workers | 6 | 1766 |
| tests/daemon/attach | 10 | 763 |
| &nbsp;&nbsp;harnesses/actors | 23 | 5366 |
| &nbsp;&nbsp;harnesses/agent_sdk | 18 | 3846 |
| &nbsp;&nbsp;harnesses/agy | 6 | 1638 |
| &nbsp;&nbsp;harnesses/carrier | 13 | 3249 |
| &nbsp;&nbsp;harnesses/codex | 46 | 10674 |
| &nbsp;&nbsp;harnesses/collision | 6 | 578 |
| &nbsp;&nbsp;harnesses/contracts | 7 | 1626 |
| &nbsp;&nbsp;harnesses/headless | 2 | 338 |
| &nbsp;&nbsp;harnesses/interactive | 26 | 4445 |
| &nbsp;&nbsp;harnesses/pi | 53 | 11153 |
| &nbsp;&nbsp;harnesses/providers | 13 | 1581 |
| &nbsp;&nbsp;harnesses/python | 6 | 1364 |
| &nbsp;&nbsp;harnesses/turn_delivery | 3 | 164 |
| contract/inbox-watch (non-Python, goes with inbox_watch) | 26 | 3197 |

Bucket A files:

- tests/daemon/application/transport/channel/summary/batch/test_batch_request_text_fields.py (425)
- tests/daemon/cells/observability/state/test_quiet_owner.py (42)
- tests/daemon/channels/mcp/contracts/batch/test_mcp_wake_batch.py (252)
- tests/daemon/channels/mcp/contracts/test_mcp_wake.py (276)
- tests/daemon/channels/mcp/lifecycle/supersession/support.py (216)
- tests/daemon/channels/mcp/lifecycle/test_mcp_channel_notify_transport_gone.py (151)
- tests/daemon/harnesses/agent_sdk/driver/client_contracts/test_client_contracts.py (307)
- tests/daemon/harnesses/agent_sdk/fixture/test_fake_claude_sdk.py (182)
- tests/daemon/harnesses/agent_sdk/test_readiness.py (50)
- tests/daemon/harnesses/agent_sdk/test_worker_buffer.py (268)
- tests/daemon/harnesses/agent_sdk/test_worker_cli_version.py (108)
- tests/daemon/harnesses/carrier/test_carrier_contract.py (314)
- tests/daemon/harnesses/carrier/test_codex_turn_report_relay.py (163)
- tests/daemon/harnesses/codex/test_codex_carrier_inbox_watch.py (416)
- tests/daemon/harnesses/codex/transport/test_seam.py (49)
- tests/daemon/harnesses/codex/transport/test_server_requests.py (220)
- tests/daemon/harnesses/codex/whole_terminal/test_failure_recovery.py (239)
- tests/daemon/harnesses/codex/whole_terminal/test_pending_order.py (168)
- tests/daemon/harnesses/interactive/review/test_reconciliation_pressure.py (48)
- tests/daemon/harnesses/interactive/test_codex_carrier_replay.py (680)
- tests/daemon/harnesses/interactive/test_interactive_carrier_actor_runtime.py (475)
- tests/daemon/harnesses/interactive/test_settlement_fact_drop_retry.py (190)
- tests/daemon/harnesses/pi/configuration/launch_trust/test_pi_sdk_required.py (92)
- tests/daemon/harnesses/pi/connections/test_lifecycle.py (179)
- tests/daemon/harnesses/pi/extension/_pi_attach_support.py (571)
- tests/daemon/harnesses/pi/extension/local_ipc/test_pi_local_ipc.py (178)
- tests/daemon/harnesses/pi/extension/test_pi_mobe_extension.py (553)
- tests/daemon/harnesses/pi/rpc/process/failure/test_failure.py (97)
- tests/daemon/harnesses/pi/rpc/process/ownership/test_ownership.py (912)
- tests/daemon/harnesses/pi/rpc/process/ownership/test_reclaim_review.py (282)
- tests/daemon/harnesses/pi/rpc/process/ownership/test_startup_cleanup.py (201)
- tests/daemon/harnesses/pi/rpc/process/support.py (227)
- tests/daemon/harnesses/pi/rpc/test_pi_final_text.py (46)
- tests/daemon/harnesses/pi/rpc/test_pi_steer.py (153)
- tests/daemon/inbox_watch/test_golden_cases.py (123)
- tests/daemon/ipc/retired_launch/test_session_turn_refresh_removed.py (130)
- tests/daemon/maintenance/test_wake_resignal_policy.py (203)
- tests/daemon/pac/workflows/runtime/graph_service/workers/test_workers.py (355)
- tests/daemon/progress/test_progress_end_to_end.py (451)
- tests/daemon/progress/test_progress_pump.py (215)
- tests/daemon/sessions/restart/test_claude_restart.py (218)
- tests/daemon/sessions/test_session_ref_resume.py (887)
- tests/daemon/turns/test_turn_failure_reporting.py (395)
- tests/daemon/turns/test_turn_stall_watch.py (422)
- tests/integration/desktop/test_desktop_sdk_bootstrap.py (28)
- tests/integration/hosted/gate/test_loopback_sdk_prewarm.py (197)
- tests/tooling/contracts/test_daemon_openapi_contract.py (418)

Bucket B files:

- tests/daemon/agent_directory/test_writer_inputs.py (168)
- tests/daemon/application/ports/test_daemon_home_runtime_wiring.py (282)
- tests/daemon/cells/observability/recovery/test_run_owners.py (39)
- tests/daemon/cells/reconcile/startup/test_interactive_turn_drain.py (341)
- tests/daemon/channels/adapters/test_channel_carrier_contract.py (502)
- tests/daemon/channels/adapters/test_channel_owner_identity.py (487)
- tests/daemon/channels/adapters/test_channel_turn_refresh.py (374)
- tests/daemon/channels/adapters/test_review_e1c.py (79)
- tests/daemon/channels/mcp/contracts/test_mcp_channel.py (972)
- tests/daemon/channels/mcp/lifecycle/supersession/handoff/test_handoff.py (678)
- tests/daemon/channels/mcp/lifecycle/test_channel_poll_survives_refresh_overload.py (102)
- tests/daemon/channels/mcp/lifecycle/test_channel_waits_on_doorbell.py (431)
- tests/daemon/channels/mcp/lifecycle/test_mcp_channel_restart.py (983)
- tests/daemon/channels/mcp/test_mcp_error_codes.py (357)
- tests/daemon/channels/member_rig.py (152)
- tests/daemon/delivery/providers/test_batch_claim_lifecycle.py (477)
- tests/daemon/harnesses/actors/authority/lifecycle/test_lifecycle.py (983)
- tests/daemon/harnesses/actors/authority/turns/test_scoped_member.py (176)
- tests/daemon/harnesses/agent_sdk/driver/delivery/test_delivery.py (453)
- tests/daemon/harnesses/agent_sdk/driver/identity/test_identity.py (623)
- tests/daemon/harnesses/agent_sdk/driver/identity/test_legacy_credential.py (184)
- tests/daemon/harnesses/agent_sdk/driver/support.py (283)
- tests/daemon/harnesses/agent_sdk/test_agent_sdk_dependency.py (699)
- tests/daemon/harnesses/agent_sdk/test_agent_sdk_force_stop.py (240)
- tests/daemon/harnesses/agent_sdk/test_launch_policy.py (443)
- tests/daemon/harnesses/agy/test_acp_client.py (483)
- tests/daemon/harnesses/agy/test_acp_process.py (217)
- tests/daemon/harnesses/carrier/test_batch_injection_paths.py (229)
- tests/daemon/harnesses/codex/app_server/delivery/test_delivery.py (374)
- tests/daemon/harnesses/codex/app_server/ownership/test_ownership.py (563)
- tests/daemon/harnesses/codex/app_server/session/test_idle_recovery.py (128)
- tests/daemon/harnesses/codex/app_server/session/test_session.py (204)
- tests/daemon/harnesses/codex/app_server/startup/test_startup.py (995)
- tests/daemon/harnesses/codex/app_server/startup/test_version_warning.py (92)
- tests/daemon/harnesses/codex/app_server/support.py (498)
- tests/daemon/harnesses/codex/launch/test_full_access.py (94)
- tests/daemon/harnesses/codex/launch/test_member_terminals.py (140)
- tests/daemon/harnesses/codex/native_home/home_contracts/test_config_drift.py (142)
- tests/daemon/harnesses/codex/native_home/home_contracts/test_home_contracts.py (999)
- tests/daemon/harnesses/codex/test_codex_carrier_contract.py (918)
- tests/daemon/harnesses/codex/test_codex_carrier_settlement.py (578)
- tests/daemon/harnesses/codex/whole_terminal/support.py (423)
- tests/daemon/harnesses/codex/whole_terminal/test_member_carrier.py (443)
- tests/daemon/harnesses/codex/whole_terminal/test_whole_terminal.py (561)
- tests/daemon/harnesses/contracts/test_harness_model_provider.py (451)
- tests/daemon/harnesses/contracts/test_reasoning_effort.py (272)
- tests/daemon/harnesses/interactive/claude_connector/test_codex_production.py (379)
- tests/daemon/harnesses/interactive/member_channel/test_end_replay.py (194)
- tests/daemon/harnesses/interactive/member_channel/test_mcp_reports.py (68)
- tests/daemon/harnesses/interactive/member_channel/test_reports.py (268)
- tests/daemon/harnesses/interactive/recovery/test_codex_pair.py (95)
- tests/daemon/harnesses/pi/configuration/test_pi_controlled_loader.py (924)
- tests/daemon/harnesses/pi/configuration/test_pi_provider_credentials.py (522)
- tests/daemon/harnesses/pi/configuration/test_pi_session_provider_rebind.py (437)
- tests/daemon/harnesses/pi/rpc/process/delivery/test_cell_route.py (138)
- tests/daemon/harnesses/pi/rpc/process/protocol/test_protocol.py (439)
- tests/daemon/harnesses/pi/rpc/test_pi_rpc_provider_error.py (567)
- tests/daemon/harnesses/pi/rpc/test_pi_worker_channel.py (265)
- tests/daemon/harnesses/providers/configuration/test_claude_context_window.py (260)
- tests/daemon/harnesses/providers/native_confirmation/test_carriers.py (52)
- tests/daemon/harnesses/providers/native_confirmation/test_codex_selection.py (56)
- tests/daemon/harnesses/turn_delivery/authentication/test_auth_failure_classification.py (162)
- tests/daemon/inbox/admission/test_inbox_prune_does_not_wedge_fifo.py (268)
- tests/daemon/ipc/contracts/agent/inventory/test_unified_member_start.py (955)
- tests/daemon/lifecycle/observation/test_review_regressions.py (104)
- tests/daemon/pac/authority/test_pac_carrier_identity.py (138)
- tests/daemon/session_plugins/test_session_plugin_host.py (500)
- tests/daemon/turns/test_turn_actor_runtime.py (693)
- tests/daemon/turns/test_turn_admission_reason.py (144)
- tests/daemon/turns/test_turn_process_family.py (69)
- tests/daemon/turns/unified_hooks/test_unified_hooks.py (935)
- tests/daemon/workers/test_worker_identity.py (527)
- tests/daemon/workers/test_worker_proxy_codex_seam.py (144)
- tests/daemon/workers/test_worker_relay.py (708)
- tests/identity/agents/configuration/test_agent_env_close.py (347)
- tests/identity/agents/configuration/test_agent_env_injection.py (544)
- tests/identity/agents/home/roots/test_agent_home_p23_cc_native.py (526)
- tests/identity/configuration/test_p1_config_roots.py (206)
- tests/identity/providers/authentication/test_provider_auth_hook.py (584)
- tests/kernel/processes/test_process_liveness_contract.py (123)
- tests/kernel/timers/test_backoff_exponent_overflow.py (260)
- tests/shell/cli/agents/codex/test_settlement.py (751)
- tests/shell/cli/agents/test_cli_pi_interactive.py (106)

## Dependencies

- pyproject.toml / uv.lock: no removal. `claude-agent-sdk` is in neither. It is pinned in code and fetched at run time by `uv run --isolated --with claude-agent-sdk==<AGENT_SDK_VERSION>` (core/edge/adapters/harness/agent_sdk/__init__.py, `sdk_worker_command`). Deleting agent_sdk/ removes that download.
- packaging/clients/offline_seed/inputs.py lists `claude-agent-sdk` in FORBIDDEN_HARNESS_SDKS. It is a ban, not a dependency: keep.
- `mcp` stays (the normal MCP tools). `websockets` stays (platform adapters, GUI live host); the Codex app-server client uses its own minimal WebSocket, which goes with codex/transport. `typesafe-sdk` stays while jev stays.
- npm: gui/package.json has no harness dependency. The Pi extensions import `@earendil-works/pi-coding-agent` and `typebox` and `typebox`; neither is in a package.json of this repo, so there is no entry to remove (that they resolve from the user's Pi install was not verified). External programs no longer driven headless: `agy acp`, `codex app-server`, `pi` RPC mode.
- Open PR surface (not on origin/dev, not counted above): PR #2256 `fix/prepare-sdk-before-start`, OPEN, head 64f81fad68938ac5237f2d60860bef90629c3426, +10655/-363, 122 files. It adds the SDK preparation/download owner (agent_sdk/dependency.py, 612 lines) and `tests/daemon/harnesses/agent_sdk/dependency/`, plus changes across actor, lifecycle manager, cells and GUI. Moot under hc-only if the SDK goes; if it merges first, this inventory grows and the GUI/lifecycle parts must be unwound. PR #2425 (design doc on harness lifecycle and the Codex carrier boundary, docs only) overlaps the subject.
- Scripts that name deleted modules and need pruning: scripts/ci/module-boundary-baseline.json, module_boundaries_rules.py, unbounded-waits-baseline.json, engine-leaks-baseline.json.

## Actor and turn_delivery

Generic scheduling and lifecycle (keep): actor/actor.py, behaviors/{lifecycle,process_events,reconcile,desired,incarnation}.py, io_port.py, contracts.py, facade.py; the start/stop/liveness handlers in behaviors/delivery/__init__.py. None of these is a client connection: the connection lifecycle (connect, reconnect, resume, readiness, turn pump) lives in streaming/, turn_delivery/turn/ and the adapters, not in the actor.

Delivery plane inside the actor (depends on jev):
- behaviors/delivery/__init__.py `_on_drain_results`, `_scan_results`, `_on_claim_results`, `_on_claim_scan_completed`, `_on_settle_result`, `_release_unclaimed_*`, `_on_drain_progress` (lines in the table note): consume results of a `StreamingHarnessProcess`. TUI replies arrive through MCP/CLI, so only jev still needs them.
- behaviors/delivery/gate.py `_on_dispatch` and `_select_member`: calls `process.enqueue`; requires stamp source `headless`. Stays for jev; it is also the natural admission point for an hc `terminal.send` (design choice, not existing code). `_on_steer` goes: no surviving process has `steer`.
- turn_delivery/turn/ (TurnRuntime, about 1,000 lines in turn_runtime.py): per-process FIFO, interrupt, steer, completion relay. Its only consumer is streaming/process.py, so DELETE, except `TurnDeliveryProjection` in turn_ports.py, which app/hooks/service.py imports. If the design wants a daemon-side send queue per terminal, that is a reuse decision.
- turn_delivery/{service,protocol}.py and channel/{templates,worker_channel}: hook exchange and tool policy, not a connection: keep.

## Surviving code that imports a DELETE module (checked by AST over src/mobe)

Each needs an edit in the same step as the deletion:
- Re-export facades: codex/__init__, codex/interface/__init__, agy/__init__, edge/api/mcp/__init__, mcp/channel/__init__, runtime/harness/__init__, runtime/ports/interface.py and ports/__init__.py (InboxWatch), edge/api/__init__ (registers agent.member.*).
- Dropped branches: terminals/connector/{__init__,process}.py, terminals/members.py, mcp/entry.py, mcp/server.py (channel adapter parameter), codex/app_server.py (transport, class only), runtime/harness/runtime/launcher.py.
- Real moves: agy/projection.py imports AgyStartPreconditionError from protocol.py; launcher.py imports the observer types through streaming/protocol.py (import them from runtime.ports); app/hooks/service.py imports TurnDeliveryProjection.
The kept-calls-dropped direction was checked only for codex/native_env.py (the dropped functions are called only from deleted code; the TUI mounts mobe MCP through launch/inputs.py and interactive_channel_config_args) and connector/process.py (it does call what is dropped; see table note).

## Appendix: mixed files outside the four folders (not sized, not counted)

These do not exist only for a harness connection, so they have no table row. Found by term search; not all were read in full.
- Carrier/channel references: kernel/impl/contracts/execution/session.py (SESSION_CARRIER_SOURCES, fetch marker go; reply_message_id stays), core/runtime/ports/interface.py and ports/__init__.py (re-exports), cli/runtime/machine_argv.py (legacy claude-channel argv; retire or keep for upgrades), core/app/upgrade/steps/mcp_entry.py (keep: upgrade history), cli/commands/doctor/commands.py, core/app/hooks/service.py, core/app/application/messaging/{inbox_surface/queries,delivery/status_queries}.py, core/domain/cells/{reconcile/core,observability/projection,observability/reducer}.py, core/edge/api/request_catalog/worker_relay/, kernel/impl/contracts/channels/worker_channel.py, kernel request_declarations/declarations.json (generated; agent.member.* methods go).
- Headless/interactive split (the single-mode change): kernel/impl/facts/launch_spec/{spec,args}.py, core/runtime/ports/harness/{streaming,capabilities}.py, core/app/composition/cell_delivery/{__init__,headless,port}.py (keep for jev and as the dispatch envelope), core/app/runtime/{bridge,reconcile,results,batch_claims}.py (relay a headless final reply; decided by the same reply-by-tool rule), core/app/processes/process_owner.py, cli/commands/agent/runtime/{start,down}.py, request_catalog/agent/*, domain/cells/actor/*, engine/teleport/*, gui/src/features/agents/impl/.
- Not relevant despite the word "carrier": clients/native/mobile-bridge (PairingCarrier). packaging/clients/{verify_runtime,smoke_*}.py and gui provider-accounts hits were not examined.

## Method and limits

- Read-only, from `git show origin/dev` blobs. Verdicts rest on file headers, top-level symbols, key function bodies and import searches, not a full read of every file. Nothing was run or measured against a real harness.
- DELETE means deletable once the hc send/status path exists; several files cannot be deleted before it.
- SHRINK "stays": `AST` = file lines minus named symbol spans (imports not trimmed); `AST+hdr` = kept symbol spans plus a header allowance; `estimate` = judgement.
- New code not in these numbers: hc send plus status reader in the daemon, Codex and agy branches in connector/prepare.py, session-id discovery.
- Test buckets use static imports only; tests that drive a deleted path through fakes, subprocesses or strings are missed. Bucket A is "likely delete", not verified.

## Least certain items (what decides each)

1. Fresh session reference for Codex (and agy): today the only discovery found is app-server `discover_thread`; hc terminal status carries state/kind/since, no session id. Without a replacement, "session resume" does not work.
2. codex/launch/validation.py (582) and server-request approval handling: is an equivalent pre-launch check and no-prompt policy needed for a TUI? full_access/`-a never` behaviour in capabilities.py says MCP calls are refused under some approval modes.
3. agy: no hc connector exists (`claude`, `pi`, `codex` only). projection.py and the whole folder's future depend on an agy TUI that can be hosted.
4. Key-model connections: the interactive launcher refuses injected keys and model bindings (runtime/launcher.py `_start_interactive`); pi/bindings and pi_model_binding.mjs depend on that decision. agent_sdk's auth validation may need a new home.
5. Pi reply path: keep pi_mobe.ts extension, or CLI.
6. jev: if it were dropped or moved off the actor, the JEV rows, the result-claim plane and part of the gate also go.
7. worker_relay.py, native_auth.py: see table notes.
