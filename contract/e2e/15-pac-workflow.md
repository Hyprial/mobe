# E2E-015: PAC workflow dispatch

## Preconditions

An installed checkout CLI, Python 3.12, and local process creation are required.
`[REAL ENV]` Pi and an explicit Magpie executable (`MOBE_E2E_MAGPIE`) are
required; the daemon uses its own pinned hc. If one is missing, the runner
reports BLOCKED, which is not a pass. The Agents
are real, only their model is a script on this machine, so no provider
credentials and no real model are used.

## Steps

Run `uv run --python 3.12 python contract/e2e/run-pac-workflow.py`.
The runner uses an isolated home/state/socket and the checkout's installed CLI.
It starts a real daemon and real Pi Agents in terminals. The scripted model
only tells an Agent which tool to call. An Agent reads a step with its own
`harness_read` and completes or fails it with `workflow_complete` or
`workflow_fail`. This is CLI, daemon and Agent evidence, not evidence about a
real model or provider.

## Assertions

The gate covers graph plan/run/inspect, dependency-triggered workers, authenticated
explicit completion, graph-close reclamation, operation-key replay, daemon
restart, the legacy write barrier, and SQLite integrity. Removing the sole routine reclaims the
coordinator process it owns. Removing a routine that borrows a worker keeps that
worker running. Negative and policy cells additionally live in
`tests/daemon/pac/workflows/runtime/graph_service/` and
`tests/daemon/pac/workflows/cutover/test_pac_workflow_cutover.py`. The runner retains its isolated evidence
path and stops its owned daemon on every exit path.

Fixture authors read each created agent's official `a.<id>` URI from the agent
registry rather than constructing a URI from its display name. An actor whose
flags the runner drives itself is a started Agent that the model leaves alone;
the runner presents the `sessionRef` that `agent start` printed for it. A
rejected, forged or stale binding remains a failed assertion.
The routine status retains its declarative `produces` spelling.

Managed graph owners retain their logical roster spelling. Local managed
requests go to the official agent URI proven by the current registry entry,
the worker receipt and the graph roster. Missing or stale proof must prevent
delivery to a name alias. The same identity check applies to reported outcomes
and expiry of the queued request. For a step that the Agent fails, the runner
requires the reason that the Agent gave, exactly one attempt of the model for
that graph, and a message that reached an official Agent id of the same owner
and node. A missing, repeated or foreign attempt fails.

The expansion-v1 acceptance extension is isolated and credential-free. It
uses a daemon-trusted `pac-expansion.json`, a parent planner plus system-owned
placeholder, and a disposable local Git repository. It must prove invalid
completion leaves the planner requested, valid completion atomically binds one
child, managed execute nodes receive distinct pinned worktrees, exact replay
returns the same child, child terminal state projects to the placeholder, and
clean cleanup removes only the worktree while preserving its branch and
commits. Scripted-model and local Git evidence are not real-provider or OS
sandbox evidence.

Old reply-prefix/ACK matching, retry/backoff and automatic summary behavior are
retired. Their test scenarios are not run against the new execution semantics.

## Cross-node extension

E2E-015 runs both local and cross-node scenarios. To run only the cross-node
part, use `uv run python contract/e2e/run-pac-cross-node.py` for two real
isolated daemons connected only by an ephemeral localhost Zenoh endpoint. Their
owners differ. A real Pi on the scripted model proves cross-node completion,
the return of a reported failure, borrowed-process survival, session forgery rejection,
cancellation fencing, durable offline completion across both daemon restarts,
and a real scheduled routine occurrence using a borrowed remote actor. Exact
owned PIDs and daemon locks must clear before the runner prints PASS. This is
cross-node protocol evidence, not evidence from separate physical hosts or a
production tailnet/provider account.

See `tests/daemon/pac/workflows/delivery/test_pac_remote_workflow.py` for modified-grant rejection, duplicate
and conflicting outcomes, lost acknowledgements, transitive rework withdrawal,
fixed-deadline guards, no capability in prompts, and reset replay isolation.
Remote expansion cells additionally cover feature refusal, full-frame bounds,
invalid-to-correct attempt CAS, accepted conflict, and origin-scoped preview.
