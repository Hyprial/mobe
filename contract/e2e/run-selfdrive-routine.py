#!/usr/bin/env python3
# S8b (2026-12-07, t1rd ruling A applied to the remaining runners): the duty
# actor's read and write identity comes from the formal ``agent start`` entry,
# not the retired ``session.register`` + ``session.heartbeat`` pair.  It is a
# daemon-started headless member on the deterministic fake codex in plain
# ``complete`` mode (turns end, no flag is touched), so the runner still makes
# the one explicit completion.  A PATH wrapper records the
# ``MOBE_WORKER_ACTOR`` / ``MOBE_WORKER_SESSION_REF`` the daemon minted; the
# runner presents that pair, and after the daemon restart it takes the pair
# the daemon minted for the resumed worker instead of re-registering (the
# personality declares a model because a resumed Codex thread requires one).  A
# live member takes its rows as turns, so the rows it was handed are the
# pending rows plus the turns in its worker log, read back with
# ``message.read_body`` under its session.
"""E2E-016: real Taskwarrior source, explicit PAC completion and slot dedup."""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
import tempfile
import time

import yaml

import sys

# Stand on its own when loaded by path (spec_from_file_location in the CI
# baseline tests), not only when run as a script: the sibling helper module
# lives next to this file.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _daemon_runner import IsolatedDaemon, mobe_executable, short_temp_root

ROOT = Path(__file__).resolve().parents[2]
FAKE_CODEX = ROOT / "tests" / "fixtures" / "harnesses" / "fake_codex_app_server.py"
ROUTINE = "e2e-selfdrive"
ACTOR_NAME = "duty-driver"


def install_member_harness(daemon):
    """Put a recording fake ``codex`` on the daemon's PATH."""

    binary = daemon.root / "bin"
    binary.mkdir(mode=0o700)
    records = daemon.root / "worker-sessions"
    records.mkdir(mode=0o700)
    wrapper = binary / "codex"
    wrapper.write_text(
        "#!/bin/sh\n"
        "printf '%s %s\\n' \"$MOBE_WORKER_ACTOR\" \"$MOBE_WORKER_SESSION_REF\" > "
        + shlex.quote(str(records)) + "/$$\n"
        "exec " + shlex.quote(sys.executable) + " " + shlex.quote(str(FAKE_CODEX))
        + ' "$@"\n'
    )
    wrapper.chmod(0o700)
    daemon.env.update(
        PATH=str(binary) + os.pathsep + daemon.env.get("PATH", ""),
        CODEX_HOME=str(daemon.root / "codex-home"),
        FAKE_CODEX_MODE="complete",
    )


def personality(daemon):
    """A credential-free codex personality; resuming a thread needs its model."""

    path = daemon.root / "personality"
    config = path / "native" / "codex" / "config.toml"
    if not config.exists():
        config.parent.mkdir(parents=True)
        config.write_text('cli_auth_credentials_store = "ephemeral"\nmodel = "fixture"\n')
        config.chmod(0o600)
    return path


def start_member(daemon, name, workspace):
    member = daemon.command(
        "agent", "start", "codex", "--name", name, "--cwd", str(workspace),
        "--headless", "--json",
    )
    assert member.get("ok") and member.get("running") is True, member


def worker_session(daemon, actor, after=0.0, timeout=45.0):
    """The newest daemon-minted session ref a carrier for *actor* received after *after*."""

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = None
        for record in sorted((daemon.root / "worker-sessions").iterdir(),
                             key=lambda item: item.stat().st_mtime):
            owner, _, ref = record.read_text().strip().partition(" ")
            if owner == actor and ref and record.stat().st_mtime > after:
                found = ref
        if found:
            return found
        time.sleep(0.2)
    raise AssertionError(f"no minted worker session for {actor} after {after}")


def turn_message_ids(daemon, actor):
    found = []
    for log in sorted((daemon.root / "state" / "logs" / "workers").glob("codex-*.jsonl")):
        for line in log.read_text().splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("event") == "worker.turn.started" and event.get("actorId") == actor:
                found.append(str(event["messageId"]))
    return list(dict.fromkeys(found))


def pending(daemon, actor, session):
    """Every row the member was handed: still pending, or taken as a turn."""

    rows = daemon.request(
        "message.pending.list", {"actor": actor, "sessionRef": session}
    )["messages"]
    seen = {str(item.get("messageId")) for item in rows}
    for message_id in turn_message_ids(daemon, actor):
        if message_id in seen:
            continue
        try:
            rows.append(daemon.request(
                "message.read_body",
                {"actor": actor, "sessionRef": session, "messageId": message_id},
            ))
        except AssertionError as error:
            if "MESSAGE_BODY_UNAVAILABLE" not in str(error):
                raise
    return rows


def body_text(
    daemon, message_id, actor, session
) -> str:
    """The body behind a summary-only pending row (design §7).

    Hard cut C07: a pending row carries the summary and the byte count, never
    the body.  The task uuid lives in the body of the dispatched turn, so the
    runner reads it on demand exactly as a carrier would.
    """

    result = daemon.request(
        "message.read_body",
        {"actor": actor, "sessionRef": session, "messageId": message_id},
    )
    return str(result.get("message") or "")


def main() -> int:
    root = Path(
        tempfile.mkdtemp(prefix="mobe-e2e-016-", dir=short_temp_root())
    ).resolve()
    daemon = IsolatedDaemon(mobe_executable(), root, "sd-e2e016-node")
    data = root / "taskdata"
    data.mkdir()
    taskrc = root / "taskrc"
    taskrc.write_text(f"data.location={data}\nconfirmation=off\n")
    daemon.env.update(TASKDATA=str(data), TASKRC=str(taskrc))
    started = False
    try:

        def task(*args):
            result = subprocess.run(
                ["task", *args],
                env=daemon.env,
                text=True,
                capture_output=True,
                timeout=30,
            )
            assert result.returncode == 0, result.stderr
            return result.stdout

        task("add", "Review source-mode dispatch", "+selfdrive", "+dispatch")
        task("add", "Untagged control")
        tasks = json.loads(task("+selfdrive", "-blocked", "export"))
        assert len(tasks) == 1
        assert {"selfdrive", "dispatch"}.issubset(tasks[0].get("tags", [])), tasks
        task_uuid = tasks[0]["uuid"]
        install_member_harness(daemon)
        started = True
        daemon.start()
        workspace = root / "workspace"
        workspace.mkdir(mode=0o700)
        created = daemon.command(
            "agent", "create", "--name", ACTOR_NAME, "--config", str(personality(daemon)),
            "--cwd", str(workspace), "--json",
        )
        actor = created["agent"]["uri"]
        assert daemon.command("routine", "list", "--json")["routines"] == []
        (home,) = daemon.request("agent.home-census", {"actor": ACTOR_NAME})["agents"]
        assert home["homeProvisioned"] and home["uri"] == actor, home
        cell = daemon.request("agent.cell.get", {"name": ACTOR_NAME})["cell"]
        assert {"ref": actor, "role": "harness"} in cell["members"], cell
        start_member(daemon, ACTOR_NAME, workspace)
        session = worker_session(daemon, actor)
        sent = daemon.command(
            "message", "send", "--from", "user:e2e", "--to", actor, "--summary", "Before routine registration",
            "Message to the unbound agent", "--json",
        )
        assert body_text(daemon, sent["messageId"], actor, session) == "Message to the unbound agent"
        spec = {
            "version": 2,
            "mode": "source",
            "name": ROUTINE,
            "actor": actor,
            "schedule": {"interval": "60s"},
            "source": {"kind": "taskwarrior", "filter": "+selfdrive -blocked"},
            "policy": {
                "routes": [{"tag": "dispatch", "target": "self"}],
                "default": "escalate",
                "task_template": "Coordinate {{task.description}} (task {{task.uuid}}).",
            },
            "limits": {"max_in_flight": 1},
            "on_task_timeout": {"action": "escalate", "escalate_to": "user:e2e"},
        }
        path = root / "routine.yaml"
        path.write_text(yaml.safe_dump(spec))
        other = daemon.command("agent", "create", "--name", "retired-duty-agent", "--json")["agent"]
        retired = root / "retired-duty.yaml"
        retired.write_text(yaml.safe_dump({
            "version": 2, "mode": "scheduled", "name": "retired-duty", "actor": other["uri"],
            "schedule": {"interval": "15m"}, "task": "Isolated auxiliary duty.",
            "on_task_timeout": {"action": "escalate", "escalate_to": "user:e2e"},
        }))
        daemon.command("routine", "add", str(retired), "--json")
        daemon.command("routine", "add", str(path), "--json")
        assert daemon.command("routine", "remove", "retired-duty", "--json")["removed"]
        remaining = daemon.command("routine", "list", "--json")["routines"]
        assert [r["name"] for r in remaining] == [ROUTINE], remaining

        def routine_dispatch():
            """The one PAC turn whose body names this task uuid.

            The turn summary is ``workflow:<graph>#work``; the routine's task
            text (and its ``task.uuid``) is only in the body, so filter the
            candidate rows by the ``pac-wf-`` conversation prefix first and
            then read the body.
            """

            for item in pending(daemon, actor, session):
                if not str(item.get("conversationId", "")).startswith("pac-wf-"):
                    continue
                if task_uuid in body_text(daemon, item["messageId"], actor, session):
                    return item
            return None

        message = daemon.wait(
            routine_dispatch, lambda item: item is not None, timeout=120
        )
        assert message["conversationId"].startswith("pac-wf-")
        assert all(
            "Untagged control" not in body_text(daemon, m["messageId"], actor, session)
            for m in pending(daemon, actor, session)
        )

        def runs():
            records = [
                r
                for r in daemon.command("workflow", "list", "--json")["runs"]
                if r["routineName"] == ROUTINE
            ]
            with closing(sqlite3.connect(root / "state" / "pac-graph.sqlite3")) as database:
                operation_keys = {
                    row[0]: row[1]
                    for row in database.execute(
                        "SELECT graph_id, operation_key FROM graphs "
                        "WHERE graph_id IN (SELECT graph_id FROM workflow_graphs "
                        "WHERE routine_name = ?)",
                        (ROUTINE,),
                    )
                }
            return [
                {**record, "operationKey": operation_keys[record["graphId"]]}
                for record in records
            ]

        assert len(runs()) == 1
        graph = runs()[0]["graphId"]
        daemon.command(
            "message",
            "send",
            "--from",
            actor,
            "--to",
            actor,
            "--conversation",
            message["conversationId"],
            "--reply-to",
            message["messageId"],
            "--summary",
            "DONE this reply is not completion",
            "DONE this reply is not completion",
            "--json",
        )
        status = daemon.command("workflow", "inspect", graph, "--json")
        node = status["nodes"][0]
        assert status["state"] == "running" and node["flag"] is False
        assert node["requestId"] and node["deadlineMs"] > 0, node
        daemon.command("routine", "pause", ROUTINE, "--json")
        daemon.stop()
        daemon.wait_stopped()
        restarted_at = time.time()
        daemon.start()
        session = worker_session(daemon, actor, after=restarted_at)
        paused = daemon.command("routine", "status", ROUTINE, "--json")
        assert paused["enabled"] is False and [run["runId"] for run in paused["inFlight"]] == [graph], paused
        restored = daemon.command("workflow", "inspect", graph, "--json")
        assert restored["state"] == "running", restored
        restored_node = restored["nodes"][0]
        for field in ("nodeId", "requestId", "deadlineMs"):
            assert restored_node[field] == node[field], restored_node
        daemon.request(
            "workflow.complete",
            {
                "graphId": graph,
                "nodeId": node["nodeId"],
                "requestId": node["requestId"],
                "reasonRef": "e2e:source-result",
                "actor": actor,
                "sessionRef": session,
            },
        )
        daemon.wait(
            lambda: daemon.command("workflow", "inspect", graph, "--json"),
            lambda value: value["state"] == "completed",
        )
        assert (
            daemon.command("workflow", "inspect", graph, "--json")["nodes"][0][
                "reasonRef"
            ]
            == "e2e:source-result"
        )
        outcome = daemon.wait(
            lambda: daemon.command("routine", "status", ROUTINE, "--json"),
            lambda value: "done" in value.get("outcomes", []),
            timeout=120,
        )
        assert outcome["enabled"] is False and not outcome["inFlight"], outcome
        assert outcome["outcomes"] == ["done"], outcome
        records = runs()
        assert [run["graphId"] for run in records] == [graph], records
        daemon.command("routine", "resume", ROUTINE, "--json")
        operation_keys = [run["operationKey"] for run in records]
        assert all(
            key.removeprefix("workflow:").startswith(
                f"routine:{ROUTINE}:{task_uuid}:"
            )
            for key in operation_keys
        )
        assert len(operation_keys) == len(set(operation_keys)), (
            "the same admitted source slot was dispatched more than once: "
            f"{operation_keys}"
        )
        first_key = next(run["operationKey"] for run in records if run["graphId"] == graph)
        assert operation_keys.count(first_key) == 1, operation_keys
        # A later source slot may create another run; only replay of the same
        # slot is forbidden by #919.
        removed = daemon.command("routine", "remove", ROUTINE, "--json")
        assert removed.get("removed") is True, removed
        assert any(item.get("uri") == actor for item in daemon.command("agent", "list", "--json")["agents"])
    finally:
        if started:
            daemon.stop()
            daemon.wait_stopped()
    print(
        f"RESULT PASS E2E-016 source flags, ordinary-reply control, slot dedup, restart, cleanup=PASS root={root}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
