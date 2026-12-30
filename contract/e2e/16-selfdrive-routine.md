# E2E-016: source-mode routine through PAC

## Preconditions

`[REAL ENV]` Pi and an explicit Magpie executable (`MOBE_E2E_MAGPIE`) are
required; the daemon uses its own pinned hc. If one is missing, the runner
reports BLOCKED, which is not a pass. The coordinator is a real Pi in
a terminal, and only its model is a script on this machine.
Use `run-selfdrive-routine.py` with Taskwarrior installed. The runner owns an
isolated TASKDATA, TASKRC, home, daemon and coordinator.
The coordinator is explicitly created, and its official `a.<id>` URI is read
from the creation receipt. It is then started with `agent start pi --json`. It
reads its messages, and the model leaves every step alone. The runner acts with
the `sessionRef` that the start printed. After the planned daemon restart, the
runner checks that the session is the same and that the program runs.

## Steps

Run `uv run python contract/e2e/run-selfdrive-routine.py`.
The runner dispatches one request, pauses its routine, and restarts the isolated
daemon. It completes the original request while paused, verifies the outcome,
resumes the routine, then cleans up.

## Assertions

Before registering a routine, the runner checks that the new agent has a
provisioned home and a Cell with the same harness URI. It sends a message from
the owner, and the Agent reads it while the routine list is still empty. What
the Agent was handed is what its own `harness_read` returned.

The last routine of a separate borrowed agent is removed while the source-mode
routine is registered. The remaining routine dispatches and settles its task.
Tagged task selection and untagged positive control; source-mode
routine registration; route:self dispatch to the explicit borrowed actor; an
ordinary DONE reply leaves the graph running; owner/session/current-request
completion records evidence under the original request ID and deadline after
restart; the paused routine records one outcome for the only graph;
routine registration and outcome ledger survive daemon restart; exact daemon
cleanup precedes PASS. Each PAC run is checked by its durable
`routine:<routine>:<task UUID>:<slot ms>` operation key, so the same admitted
slot cannot appear twice while a later slot may create another run. No real model
or production task database is used.

The fixture uses a `dispatch` tag and asserts the exported tag set before
starting the daemon. This avoids Taskwarrior versions that parse `+route:self`
as description text and correctly send that unmatched task to default escalation.
Routine removal must confirm `removed: true` and preserve the borrowed actor.

The former reply-match completion, implicit report and repeated task execution
assertions are retired. `run-routine-template-pac-journal.py` separately exercises
the packaged PAC-journal source against a real managed workflow assignment, with
full URI ownership and an explicit completion flag.
