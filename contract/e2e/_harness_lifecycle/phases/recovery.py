"""Private scenario implementation; the entry owns configuration and patch seams.

The explicit live entry mapping avoids a second cache or copied runtime state.
These helpers do not start any scenario during import.
"""
from __future__ import annotations
from typing import Any
def run_liveness_phase(_entry: dict[str, Any], /, daemon, root, case, report):
    """``kill -9`` of the program: the Agent stays, and the next message starts it again in the same session."""

    try:
        victim = _entry['wait_running'](daemon, case.harness, case.name)["pid"]
        session = _entry['desired_entry'](root, case.harness, case.name).get("sessionRef")
        if not session:
            raise AssertionError("no session is saved")
    except (AssertionError, OSError) as error:
        report.add("FAIL", "liveness.worker-pid", str(error))
        report.block(_entry['LIVENESS_CHECKS'][1:], "the program was not identified")
        return
    report.add("PASS", "liveness.worker-pid", f"pid={victim} session={session}")

    _entry['os'].kill(victim, _entry['signal'].SIGKILL)
    try:
        daemon.wait(
            lambda: _entry['connector_row'](daemon, case.harness, case.name),
            lambda row: row.get("running") is not True,
            timeout=30.0,
        )
    except (AssertionError, OSError) as error:
        report.add("FAIL", "liveness.stopped", f"still reported as running after kill -9: {error}")
        report.block(_entry['LIVENESS_CHECKS'][2:], "the end of the program was not observed")
        return
    report.add("PASS", "liveness.stopped", "the daemon reports the program as not running")

    try:
        kept = _entry['desired_entry'](root, case.harness, case.name).get("sessionRef")
        if kept != session:
            raise AssertionError(f"saved session changed: {session} -> {kept}")
    except (AssertionError, OSError) as error:
        report.add("FAIL", "liveness.session-kept", str(error))
    else:
        report.add("PASS", "liveness.session-kept", f"the Agent and its session {session} are still saved")

    nonce = f"N{_entry['time'].time_ns()}"
    marker = f"E2E013_RECOVERED_{nonce}"
    try:
        text = _entry['roundtrip'](
            daemon,
            root,
            to=case.nickname,
            prompt=f"Harness E2E-013 recovery probe. Reply with exactly {marker} and nothing else.",
            conversation=f"e2e013-liveness-{nonce}",
            timeout=_entry['REPLY_TIMEOUT'],
        )
        if marker not in text:
            raise AssertionError("reply lacks the demanded marker")
    except (AssertionError, OSError, KeyError) as error:
        report.add("FAIL", "liveness.next-message-answered", str(error))
        report.block(_entry['LIVENESS_CHECKS'][4:], "the next message was not answered")
        return
    report.add("PASS", "liveness.next-message-answered", "the next message started the program and was answered")

    try:
        fresh = _entry['wait_running'](daemon, case.harness, case.name)["pid"]
        resumed = _entry['desired_entry'](root, case.harness, case.name).get("sessionRef")
        if fresh == victim or resumed != session:
            raise AssertionError(f"pid {victim}->{fresh}, session {session}->{resumed}")
    except (AssertionError, OSError) as error:
        report.add("FAIL", "liveness.same-session-new-process", str(error))
    else:
        report.add("PASS", "liveness.same-session-new-process", f"pid {victim}->{fresh}, session {session}")


def run_teardown_persistence_phase(_entry: dict[str, Any], /, daemon, root, cases, available, report):
    """Teardown semantics: `mobe agent stop` is manual, permanent, and must stick.

    The differential this pins (production incident 2026-08-15: four
    historical workers revived on every daemon restart because they were
    never removed from desired state): E2E-006 proves desired workers DO
    revive; nobody proved a downed worker MUST NOT.  Both halves are
    asserted here against the same restart.
    """

    case = cases["codex"]
    connector_id = f"{case.harness}:{case.name}"
    pid_before = _entry['connector_row'](daemon, case.harness, case.name).get("pid")

    try:
        downed = daemon.command("agent", "stop", case.name, "--json")
        if connector_id not in (downed.get("removed") or []):
            raise AssertionError(f"down did not remove the worker: {downed}")
    except (AssertionError, OSError) as error:
        report.add("FAIL", "teardown.down", str(error))
        report.block(_entry['TEARDOWN_CHECKS'][1:], "worker was not downed")
        return
    report.add(
        "PASS",
        "teardown.down",
        f"removed {connector_id} (pid before: {pid_before or 'none'})",
    )

    try:
        if not isinstance(pid_before, int):
            raise AssertionError("the daemon reported no process before the stop")
        daemon.wait(
            lambda: _entry['process_command'](pid_before),
            lambda command: command is None,
            timeout=20.0,
        )
    except (AssertionError, OSError) as error:
        report.add("FAIL", "teardown.process-terminated", str(error))
    else:
        report.add(
            "PASS",
            "teardown.process-terminated",
            f"process {pid_before} is gone",
        )

    try:
        if not _entry['desired_absent'](root, case.harness, case.name):
            raise AssertionError(
                f"desired state still records {connector_id} after down"
            )
    except (AssertionError, OSError, _entry['json'].JSONDecodeError) as error:
        report.add("FAIL", "teardown.desired-state-removed", str(error))
    else:
        report.add(
            "PASS",
            "teardown.desired-state-removed",
            f"{connector_id} is absent from desired-state.json.v1",
        )

    agent_uri = ""
    try:
        record = _entry['agent_record'](daemon, case.name)
        agent_uri = str(record.get("uri"))
        if _entry['connector_row'](daemon, case.harness, case.name):
            raise AssertionError(f"ps still lists connector {connector_id}")
        # New contract (persona presence): down does NOT make the row
        # disappear — the daemon-backed delivery promise stays listed and
        # deliverable — but status is the runtime verdict and must say
        # offline.  (targets: status = running?, deliverable = sendable?)
        daemon.wait(
            lambda: _entry['target_status'](daemon, agent_uri),
            lambda status: status == "offline",
            timeout=20.0,
        )
        row = _entry['target_row'](daemon, agent_uri)
        if row is None or row.get("deliverable") is not True:
            raise AssertionError(
                f"downed agent must stay a listed deliverable promise: {row}"
            )
    except (AssertionError, OSError) as error:
        report.add("FAIL", "teardown.deregistered", str(error))
    else:
        report.add(
            "PASS",
            "teardown.deregistered",
            f"connector gone from ps; {agent_uri} listed offline, still deliverable",
        )

    try:
        record = _entry['agent_record'](daemon, case.name)
        if record.get("status") == "online":
            raise AssertionError(
                "agent record reports online with no connector behind it"
            )
    except (AssertionError, OSError) as error:
        report.add("FAIL", "teardown.record-persists", str(error))
    else:
        report.add(
            "PASS",
            "teardown.record-persists",
            "down is not destroy: the agent record remains, offline",
        )

    # The key differential: restart the daemon; desired workers revive,
    # the downed one must not.
    try:
        daemon.stop()
        daemon.wait_stopped()
        daemon.start()
        revived: list[str] = []
        for other in ("claude", "pi"):
            if available.get(other, False):
                _entry['wait_running'](daemon, other, cases[other].name, timeout=120.0)
                revived.append(f"{other}:{cases[other].name}")
        # By the time the desired workers are running again, several
        # reconcile passes have completed — a resurrection would already
        # have happened.  Hold the observation a moment longer, then judge.
        _entry['time'].sleep(3.0)
        problems: list[str] = []
        if _entry['connector_row'](daemon, case.harness, case.name):
            problems.append(f"ps lists {connector_id} again")
        if not _entry['desired_absent'](root, case.harness, case.name):
            problems.append("desired state regained the downed entry")
        if agent_uri:
            status = _entry['target_status'](daemon, agent_uri)
            if status == "online":
                problems.append("targets reports the downed agent online")
            # The restart sweep re-advertises the registered agent (offline,
            # deliverable) — presence is not revival; a running connector is.
            if status is None:
                problems.append("targets lost the downed agent's registry row")
        if problems:
            raise AssertionError(
                "the downed worker revived after daemon restart: "
                + "; ".join(problems)
            )
    except (AssertionError, OSError, _entry['json'].JSONDecodeError) as error:
        report.add("FAIL", "teardown.no-revival-after-restart", str(error))
    else:
        report.add(
            "PASS",
            "teardown.no-revival-after-restart",
            f"desired workers revived ({', '.join(revived) or 'none applicable'}) "
            f"while {connector_id} stayed down: no resurrection",
        )
