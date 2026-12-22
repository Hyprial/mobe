# Critic report: AgentPort

Independent read-only review of the AgentPort commit against its parent `2825281c4d`, before the follow-up below. Condensed from the reviewer's report.

**Verdict: SOUND.** No blocking findings, four non-blocking.

## Evidence

- Syntax-tree comparison: with the 12 renames applied to the parent, and docstrings and argument annotations ignored, 45 changed Python files are identical. Product code differs only in imports and exports, the new port module, the type-check line, the `self.agents` annotation, and the `agent.rename` / `renamed_agent_status` move.
- Method specs, error lists, `preauthorize` hooks and origin forwarding are unchanged. Router and registry files are untouched.
- No executable use of an old name remains. Reverting the string lookup in `own_member/effects.py` makes 15 tests fail, against a control of 2.
- Each port method is defined by exactly one class in the `DaemonApplication` MRO.
- `agent.rename` keeps its order: refuse, rename, enter snapshot, serialize, exit. The `{"ok": True, ...}` wrapper is now built after the snapshot exits.
- `AgentDirectory.get` and `current` return `Any`, which hides a possible `None`; the callers already handled that before this change.
- No test was loosened. The provider-term lint lost four allowances.

## Non-blocking findings

- N1: one row of the "old names are gone" test named a member that never existed, so it could not fail.
- N2: no test failed when the `agent.rename` handler skipped the worker snapshot, which would drop `startupFailure` from the reply.
- N3: the handler forwarding table was partial.
- N4: `agent_credential_request` is a loose name, because it also serves `agent.provider.default`.

## A1-A8

| Rule | Result | Evidence |
| --- | --- | --- |
| A1 Domain to Contract | Pass | Handlers import the edge.api ports package; the app side uses `edge.api.interface`; module-boundary gate passes |
| A2 No Provider Leakage | Pass | No provider import added |
| A3 No Harness Leakage | Pass | No harness import added |
| A4 Port Implementation | Pass | The port module imports only `typing`; no adapter file changed |
| A5 PAC Isolation | Pass | No PAC file changed |
| A6 Graph Ownership | Pass | No storage access added or moved |
| A7 Composition Root | Pass | Implementation still bound in `core/app`; the new check line is type-checking only |
| A8 Stable Runtime Surface | Pass | No contract or generated contract file changed |

## What ran

- Static gates against the parent, a manual replay of the 12 rename rules, and seven mutations: five caught, two survived (N1, N2).
- Wider tests: 6153 passed, 2 skipped, 3 failed. Two failures were a missing `libcst` and pass with it. The third needs a real Pi SDK and is BLOCKED locally.
- Not checked: full suite, GUI, real-daemon or staging E2E, Windows, Linux, conflicts with other open pull requests.

## Follow-up in the same PR

- N1: the row now names the real old member; restoring that name makes the test fail.
- N2: a handler test covers the snapshot member and the user-agent refusal lookup; skipping the snapshot makes it fail.
- N3: `agent.provider.login` and `agent.config.rebind` joined the table; `agent.rename` has its own test.
- N4: kept. A name containing "provider" adds a new hit to the provider-term lint, and its allowance list may only shrink.
- After the review, product code changed only in one docstring sentence of the port module; the commit was then rebased onto a newer dev.
