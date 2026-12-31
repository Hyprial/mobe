#!/usr/bin/env python3
# Decisions (#2464, 2026-12-25):
# - Both Agents of the executor are real Pis in terminals, and only their model is scripted (_workflow_agents.py). The
#   origin has no Agent, so it needs neither Pi nor Magpie.
# - ``borrowed`` reads its steps and completes or fails them with its own tools. ``manual`` reads its steps too, but the
#   model leaves them alone, because the runner drives every completion, set and reset under that Agent's session.
# - That session is the ``sessionRef`` that ``agent start`` prints. The PAC write fence accepts it and still refuses a
#   forged one, also after both daemons restarted.
# - Without Pi or Magpie the result is BLOCKED.
"""Two real isolated daemons, real Pi Agents, explicit delegated return custody."""

from __future__ import annotations

import importlib.util
import json
import os
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _daemon_runner import IsolatedDaemon, free_tcp_endpoint, teardown_guard
from _terminal_agents import stopped_afterwards
from _workflow_agents import FAIL_TASK, create_worker, missing_prerequisites, start_worker, worker_pid, working_model

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "pac_gate", Path(__file__).with_name("run-pac-workflow-unified.py")
)
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)
wait, pid_gone = gate.wait, gate.pid_gone


def main():
    if missing := missing_prerequisites():
        print(f"RESULT BLOCKED E2E-015 PAC-CROSS-NODE {'; '.join(missing)}", flush=True)
        return 2
    root = Path(tempfile.mkdtemp(prefix="pac-cross-")).resolve()
    executable = Path(
        os.environ.get("MOBE_BIN", str(ROOT / ".venv/bin/mobe"))
    ).resolve()
    endpoint = free_tcp_endpoint()
    origin = IsolatedDaemon(executable, root / "origin", "pac-origin", listen=endpoint)
    executor = IsolatedDaemon(
        executable, root / "executor", "pac-executor", connect=endpoint
    )
    executor.env["MOBE_OWNER"] = "e2e-other"
    with working_model(executor) as model:
        run(root, origin, executor, model)
    print(f"RESULT PASS PAC-CROSS-NODE root={root} cleanup=PASS")
    return 0


def run(root, origin, executor, model):
    owned_pids = []

    def programs_gone():
        for pid in set(owned_pids):
            wait("Agent PID cleanup", lambda: pid_gone(pid), timeout=15)

    with (
        teardown_guard(programs_gone, record=lambda detail: print(f"RESULT FAIL teardown {detail}", flush=True)),
        stopped_afterwards(executor, origin),
    ):
        for daemon in (origin, executor):
            daemon.start()
            wait(
                "daemon restore",
                lambda: (
                    daemon.request("ping", {}).get("restore", {}).get("complete", True)
                ),
            )
        actor = create_worker(executor, "borrowed")
        manual = create_worker(executor, "manual")
        model.left_alone.add(manual)
        borrowed_session = start_worker(executor, "borrowed", root / "borrowed-workspace")
        session = start_worker(executor, "manual", root / "manual-workspace")
        assert session != borrowed_session, "two Agents have one session"
        worker = worker_pid(executor, "borrowed")
        owned_pids.extend((worker, worker_pid(executor, "manual")))

        def dispatch(
            name, task="Do the requested work.", owner=actor, role="execute", **extra
        ):
            path = root / f"{name}.yaml"
            path.write_text(
                yaml.safe_dump(
                    {
                        "version": 2,
                        "name": name,
                        "defaults": {"timeout": "5m"},
                        "nodes": [
                            {"id": "work", "owner": owner, "role": role, "task": task}
                        ],
                        **extra,
                    }
                )
            )
            return origin.command("workflow", "run", str(path), "--yes", "--json")[
                "graphId"
            ]

        def status(graph):
            return origin.command("workflow", "inspect", graph, "--json")

        graph = dispatch("native")
        wait("remote completion", lambda: status(graph)["state"] == "completed")
        os.kill(worker, 0)
        with closing(sqlite3.connect(origin.root / "state/pac-graph.sqlite3")) as db:
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM flag_events WHERE graph_id=?", (graph,)
                ).fetchone()[0]
                == 1
            )
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM nodes WHERE graph_id=? AND kind='actor'",
                    (graph,),
                ).fetchone()[0]
                == 0
            )
        print(
            "PASS remote completion by the Agent; one authoritative graph; borrow remains alive",
            flush=True,
        )

        failed = dispatch("reported-failure", task=FAIL_TASK)
        wait("remote failure policy", lambda: status(failed)["state"] == "failed")
        os.kill(worker, 0)
        print("PASS remote failure reported by the Agent; no borrowed actor stop", flush=True)

        def binding(graph):
            row = wait(
                "request published",
                lambda: next(
                    (
                        n
                        for n in status(graph)["nodes"]
                        if n["nodeId"] == "work" and n.get("requestId")
                    ),
                    None,
                ),
            )

            def remote_registered():
                # Origin publication precedes delivery on the executor. Do
                # not call its strict inspection API before this exact grant
                # is durably registered; all inspection errors after that
                # boundary still fail the scenario.
                database = executor.root / "state/pac-graph.sqlite3"
                with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
                    received = db.execute(
                        "SELECT 1 FROM remote_workflow_requests "
                        "WHERE request_id=? AND graph_id=? AND node_id=?",
                        (row["requestId"], graph, "work"),
                    ).fetchone()
                return received is not None

            # Registration and current-binding inspection share the original
            # 45s receipt budget, but have distinct failure labels.
            deadline = time.monotonic() + 45
            wait("executor registration", remote_registered, timeout=45)
            wait(
                "remote delivery current binding",
                lambda: executor.request(
                    "workflow.node.inspect",
                    {
                        "runId": graph,
                        "target": "work",
                        "actor": manual,
                        "sessionRef": session,
                    },
                )["current"],
                timeout=max(0.0, deadline - time.monotonic()),
            )
            return {
                "graphId": graph,
                "nodeId": "work",
                "requestId": row["requestId"],
                "reasonRef": "e2e:remote-proof",
                "actor": manual,
                "sessionRef": session,
            }

        cancelled = dispatch("cancelled", owner=manual, role="dispatch")
        bound = binding(cancelled)
        try:
            executor.request("workflow.complete", {**bound, "sessionRef": "forged"})
        except AssertionError as error:
            assert "CALLER_NOT_AUTHORIZED" in str(error)
        else:
            raise AssertionError("forged local binding accepted")
        origin.command("workflow", "cancel", cancelled, "--json")
        try:
            executor.request("workflow.complete", bound)
        except AssertionError as error:
            assert "WORKFLOW_REQUEST_STALE" in str(error)
        else:
            raise AssertionError("cancelled remote completion accepted")
        print("PASS local session authority and origin cancellation fence", flush=True)

        rework_path = root / "rework.yaml"
        rework_path.write_text(
            yaml.safe_dump(
                {
                    "version": 2,
                    "name": "rework",
                    "nodes": [
                        {
                            "id": "work",
                            "owner": manual,
                            "role": "dispatch",
                            "task": "Review this work.",
                        },
                        {
                            "id": "accept",
                            "kind": "end",
                            "owner": "user:e2e",
                            "task": "Accept.",
                            "after": ["work"],
                        },
                    ],
                }
            )
        )
        rework_graph = origin.command(
            "workflow", "run", str(rework_path), "--yes", "--json"
        )["graphId"]
        first = binding(rework_graph)
        assert (
            executor.request(
                "pac.flag.set", {**first, "expectedRequest": first["requestId"]}
            )["returnState"]
            == "accepted"
        )
        executor.request("pac.flag.reset", first)
        wait(
            "remote rework new request",
            lambda: (
                next(n for n in status(rework_graph)["nodes"] if n["nodeId"] == "work")[
                    "requestId"
                ]
                != first["requestId"]
            ),
        )
        fresh = binding(rework_graph)
        assert executor.request("workflow.complete", fresh)["returnState"] == "accepted"
        ready = wait(
            "human end ready",
            lambda: next(
                (
                    n
                    for n in status(rework_graph)["nodes"]
                    if n["nodeId"] == "accept" and n["state"] == "requested"
                ),
                None,
            ),
        )
        origin.request(
            "workflow.complete",
            {
                "graphId": rework_graph,
                "nodeId": "accept",
                "requestId": ready["requestId"],
                "reasonRef": "e2e:accepted",
                "actor": "user:e2e",
            },
        )
        print("PASS remote low-level flag set/reset and explicit rework", flush=True)

        pending_graph = dispatch("offline", owner=manual, role="dispatch")
        bound = binding(pending_graph)
        origin.stop()
        origin.wait_stopped()
        pending = executor.request("workflow.complete", bound)
        assert pending["returnState"] == "pending"
        executor.stop()
        executor.wait_stopped()
        executor.start()
        origin.start()
        wait(
            "restart durable outcome returned",
            lambda: status(pending_graph)["state"] == "completed",
        )
        with closing(sqlite3.connect(executor.root / "state/pac-graph.sqlite3")) as db:
            result = json.loads(
                db.execute(
                    "SELECT result_json FROM remote_workflow_outbox WHERE request_id=?",
                    (bound["requestId"],),
                ).fetchone()[0]
            )
            assert result["returnState"] == "accepted"
        print("PASS offline completion custody across both daemon restarts", flush=True)

        routine = root / "routine.yaml"
        routine.write_text(
            yaml.safe_dump(
                {
                    "version": 2,
                    "mode": "scheduled",
                    "name": "remote-routine",
                    "schedule": {"interval": "60s"},
                    "actor": actor,
                    "task": "Coordinate a remote occurrence.",
                    "on_task_timeout": {
                        "action": "escalate",
                        "escalate_to": "user:e2e",
                    },
                }
            )
        )
        origin.command("routine", "add", str(routine), "--json")

        def occurrence():
            with closing(sqlite3.connect(origin.root / "state/pac-graph.sqlite3")) as db:
                return db.execute(
                    "SELECT graph_id FROM workflow_graphs WHERE routine_name='remote-routine'"
                ).fetchone()

        occurrence_id = wait("remote scheduled occurrence", occurrence, timeout=90)[0]
        wait(
            "remote routine completion",
            lambda: status(occurrence_id)["state"] == "completed",
        )
        removed = origin.command("routine", "remove", "remote-routine", "--json")
        assert removed["removed"] is True, removed
        latest_worker = worker_pid(executor, "borrowed")
        owned_pids.extend((latest_worker, worker_pid(executor, "manual")))
        os.kill(latest_worker, 0)
        print(
            "PASS remote routine dispatch and removal leaves borrowed actor alive",
            flush=True,
        )
        for daemon in (origin, executor):
            with closing(sqlite3.connect(daemon.root / "state/pac-graph.sqlite3")) as db:
                assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
                assert not db.execute("PRAGMA foreign_key_check").fetchall()


if __name__ == "__main__":
    raise SystemExit(main())
