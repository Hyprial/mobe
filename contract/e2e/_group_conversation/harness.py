# Decision notes (E2E-031, 2026-11-19; first real runs 2026-11-20):
# - Opt-in stage (``--harness pi``), run by the hosted job of
#   mock-model-harness-e2e.yml: real Pi Agents in terminals answer a group
#   row through the mock model (``_fake_provider.FakeProvider`` with
#   ``reply_to_harness_requests``), which calls ``harness_read`` and then
#   ``harness_reply`` with the row's message id.  Nothing else is scripted:
#   the mock model cannot mention a member (``harness_send`` takes no
#   conversation or mentions), and it stops replying once a conversation holds
#   a ``harness_reply``, so each worker takes exactly one turn here.
# - Agents start as in ``run-real-harness-loopback.py`` (``_terminal_agents.py``):
#   in a terminal, with the mock model behind an isolated Magpie.
# - The stage uses its own group of two Pi agents, after the base stage, so
#   no worker is alive across the base stage's restart.
# - A pass needs exactly one reply entry per worker in the group history,
#   authored by that worker, replying to the owner's entry and carrying the
#   mock model's text: only the harness's own harness_reply writes that.
# - The reply history write precedes the inbox acknowledgement.  GC-11 polls
#   each worker's durable row after the history barrier so the assertion does
#   not race the acknowledgement, while an unacknowledged row still fails.
#   The first real runs failed 2 of 7 here: both workers replied within
#   milliseconds and the second append failed as stale (fixed in
#   conversations.groups.log); the mock model does not retry a failed reply.
"""The mock-model stage of E2E-031 (GC-11): a woken harness answers in the group."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from _model_gateway_fixture import MAGPIE_ENV
from _terminal_agents import ScriptedModel, missing_programs, stage_private_hc, start_agent, worker_log_tail

from .fixture import Expected, evidence, member_ids, require_ok, rows_for_entry, run_json, wait_for

TURN_TIMEOUT = 120.0
WORKERS = ("P1", "P2")
REPLY = "E2E031_REPLY"


def missing_harness() -> str | None:
    if missing_programs(("pi",)):
        return "pi is not on PATH"
    return None if os.environ.get(MAGPIE_ENV, "").strip() else f"missing executable: {MAGPIE_ENV}"


def gc11_harness_turn(daemon: Any, provider: Any, root: Path, owner: str, nonce: str) -> None:
    """GC-11: two Pi workers are woken by one owner message mentioning them and each answers."""

    started: list[str] = []
    try:
        stage_private_hc(daemon)
        for name in WORKERS:
            start_agent(daemon, "pi", name, root / "workspaces" / name)
            started.append(name)
        created = require_ok("message group create --member P1 --member P2", run_json(
            daemon, "message", "group", "create", "--title", f"e2e-031-pi-{nonce}",
            "--member", "P1", "--member", "P2"))
        group_id = str(created["conversationId"])
        members = member_ids(created)
        request_start = len(provider.requests)
        sent = require_ok("message send --conversation <pi group> --mention P1 --mention P2",
                          run_json(daemon, "message", "send", "--from", f"user:{owner}",
                                   "--conversation", group_id, "--mention", "P1",
                                   "--mention", "P2", "--summary", "hello", "hello pi workers"))
        entry_id = str(sent["messageId"])

        def replies() -> dict[str, list[dict[str, Any]]]:
            page = run_json(daemon, "message", "history", "--conversation", group_id, "--limit", "200")
            found: dict[str, list[dict[str, Any]]] = {}
            for entry in page.get("entries") or []:
                if (entry.get("replyTo") or {}).get("messageId") == entry_id:
                    found.setdefault(str(entry.get("from")), []).append(entry)
            return found

        found = wait_for("both Pi workers to answer in the group", replies,
                         lambda found: {members[name] for name in WORKERS} <= set(found),
                         timeout=TURN_TIMEOUT, interval=1.0)
        answered: dict[str, dict[str, Any]] = {}
        for name in WORKERS:
            own = found[members[name]]
            if len(own) != 1 or own[0].get("intent") != "reply" or own[0].get("message") != REPLY \
                    or own[0].get("conversationId") != group_id:
                raise Expected(f"{name}'s answer in the group",
                               f"exactly one reply entry with the mock model's text {REPLY!r}", own)
            answered[members[name]] = own[0]
        for name in WORKERS:
            address = next(row["address"] for row in created["members"] if row.get("displayName") == name)
            try:
                rows = wait_for(
                    f"durable row of {name} for the owner message",
                    lambda: rows_for_entry(daemon, group_id, entry_id).get(address, []),
                    lambda candidate: len(candidate) == 1 and candidate[0]["consumed"] == 1,
                    timeout=15.0,
                    interval=0.25,
                )
            except AssertionError as error:
                rows = rows_for_entry(daemon, group_id, entry_id).get(address, [])
                raise Expected(f"durable row of {name} for the owner message",
                               "exactly one row, settled by the reply", rows) from error
            if len(rows) != 1 or rows[0]["consumed"] != 1:
                raise Expected(f"durable row of {name} for the owner message",
                               "exactly one row, settled by the reply", rows)
            reply = answered[members[name]]
            if rows_for_entry(daemon, group_id, str(reply["messageId"])):
                raise Expected(f"rows for {name}'s reply", "none (a reply to the owner wakes nobody)",
                               rows_for_entry(daemon, group_id, str(reply["messageId"])))
        paths = provider.requests[request_start:]
        if not any(path.startswith("/v1/chat/completions") for path in paths):
            raise Expected("mock model requests", "Magpie called /v1/chat/completions", paths)
        evidence("GC-11", group=group_id, entry=entry_id,
                 replies={name: answered[members[name]]["messageId"] for name in WORKERS},
                 providerRequests=len(paths))
    except AssertionError as error:
        diagnostics = {name: worker_log_tail(daemon, name) for name in started}
        error.add_note("worker logs: " + json.dumps(diagnostics, default=str)[-4000:])
        raise
    finally:
        for name in started:
            daemon.command("agent", "stop", name, "--json", exits=(0, 1))


__all__ = ["REPLY", "ScriptedModel", "gc11_harness_turn", "missing_harness"]
