# PAC CLI acting principal

Issue #1734 defines one identity path for CLI commands executed inside an agent
session. The daemon session registry remains the authority; environment values
are claims that only become authenticated after the daemon matches the exact
`actor + sessionRef` pair.

## Resolution map

1. `src/mobe/core/domain/pac/workflow/identity.py:34-101` resolves a CLI binding.
   Headless managed workers use `MOBE_WORKER_ACTOR` plus the existing direct
   `MOBE_WORKER_SESSION_REF`. Interactive carriers use the same actor plus
   `MOBE_WORKER_SESSION_REF_FILE`. The file must be absolute, regular,
   owner-only, owned by the current uid, at most 4096 bytes, and contain one
   token. Partial, conflicting, unreadable, or unsafe context fails with
   `PAC_PRINCIPAL_UNVERIFIED`; it never falls back to `user:<owner>`.
2. `src/mobe/cli/commands/workflow/run.py:54-84` applies that
   binding to workflow requests. `run`, `complete`, and `fail` therefore send
   `actor + sessionRef`; an explicit `--from` must agree with the resolved
   principal. `src/mobe/cli/commands/common/support.py` applies
   the same binding to message claims, and
   `src/mobe/cli/commands/message/send.py` defaults an omitted
   `--from` only when an agent binding is present.
3. `src/mobe/core/app/application/workflows.py:440-501` accepts the local
   machine owner only as exact `user:<owner>` without a session. Agent writes
   pass through `_pac_bound_caller`.
   `src/mobe/core/app/application/actors/sessions/registry.py:758-827`
   compares the presented pair with the live interactive binding or the
   daemon-managed worker session. A persisted registration alone is not enough:
   a released or dead interactive binding is rejected. A mismatched, moved,
   retired, absent, or dead pair is rejected. Workflow endpoints expose these
   claim failures as `PAC_PRINCIPAL_UNVERIFIED`.

## Carrier map

Interactive members are started by the daemon in member terminals
(`agent.start`); the retired CLI front launchers no longer carry the binding.

- Shared member environment: the launcher projects the agent's launch
  environment through `project_interactive_environment`
  (`src/mobe/core/runtime/harness/runtime/interactive_env.py`), and the
  member-terminal connector adds the harness program's own entries
  (`src/mobe/core/app/terminals/connector/__init__.py`).
- Pi writes the known ref into its private generation directory before spawn
  and passes it with the member config: `prepare_launch` in
  `src/mobe/core/app/terminals/connector/prepare.py`.
- Claude writes the known native session to the generation's `session-ref`
  file and injects the file-backed binding: `prepare_claude_terminal` in
  `src/mobe/core/edge/adapters/harness/claude/terminal.py`.
- Codex drops the direct ref, injects the file path into the app-server pair,
  and publishes the confirmed thread ref after it is verified:
  `prepare_codex_terminals` in
  `src/mobe/core/edge/adapters/harness/codex/interface/__init__.py`.
- Headless Claude, Codex, and Pi retain their direct binding. The common source
  is `WorkerChannel.identity_environment` in
  `src/mobe/core/runtime/harness/turn_delivery/channel/worker_channel.py`.

The file-backed form avoids exposing a discovered interactive ref as a process
argument and supports Codex, whose ref is unavailable when its processes are
spawned. Possession of the file does not bypass daemon verification.

## Observable attribution and completion routing

Successful JSON from `mobe workflow run/complete/fail` and `mobe message send`
contains `actingPrincipal`. The daemon returns its verified canonical principal,
and the CLI passes that value through unchanged instead of echoing its claim.
It therefore reports owner-only relocation and bare-alias canonicalization, so
scripts can distinguish an interactive agent from the machine owner.

Workflow graph creation stores the daemon-verified caller as `created_by`.
Turn notifications go to each ready node's owner. When a node reports bounded
`outputText`, the completion/output alert goes to the verified graph creator,
not to the machine owner and not implicitly to an end/report node owner; see
`src/mobe/core/domain/pac/graphs/reactor.py:771-790`. Thus a graph started
from an interactive agent routes its completion output back to that agent.
