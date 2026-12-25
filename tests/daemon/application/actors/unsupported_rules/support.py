"""Helpers for Agents whose saved rules their program does not support (#2982).

The application, its cell runtime and its member reconcile are real; the
program is the stand-in of ``test_policy_reconcile``.  Documents are saved with
``agent.cell.update``, the entry the command line and the page use.
"""

from __future__ import annotations

from typing import Any

from mobe.core.runtime.harness.turn_delivery.channel.templates import load_worker_channel_template
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import _cell, _member, _rows
from tests.daemon.cells.actor.actor_support import wait_until

NAME = "foo"
UNSUPPORTED = ("codex", "pi", "agy")
OWN_DENY = "Bash(rm:*)"


_TOOLS = ("ack", "delegate", "progress", "read", "read_body", "reply", "send", "targets", "whoami")


def _allow(server: str, command: str) -> list[str]:
    return [*(f"mcp__{server}__harness_{tool}" for tool in _TOOLS),
            f"mcp__{server}__workflow_complete", f"mcp__{server}__workflow_fail", f"Bash({command}:*)"]


SEEDED_BEFORE = {
    "releases": {"allow": _allow("mobe", "mobe"), "deny": [
        "Bash(mobe agent destroy:*)", "Bash(mobe daemon:*)", "Bash(mobe init:*)", "Bash(mobe org fs:*)"]},
    "old-name": {"allow": _allow("harness-bridge", "hyprial"), "deny": [
        "Bash(hyprial agent destroy:*)", "Bash(hyprial daemon:*)", "Bash(hyprial init:*)",
        "Bash(hyprial org fs:*)"]},
    "first": {"allow": _allow("harness-bridge", "hyprial"), "deny": [
        "Bash(hyprial agent destroy:*)", "Bash(hyprial daemon upgrade:*)", "Bash(hyprial daemon:*)",
        "Bash(hyprial init:*)", "Bash(hyprial org:*)"]},
}


def default_rules() -> dict[str, list[str]]:
    allow, deny = load_worker_channel_template("managed-worker").member_rules()
    return {"allow": list(allow), "deny": list(deny)}


def start(app: Any, harness: str) -> None:
    started = app.handle("agent.start", {"name": NAME, "harness": harness, "cwd": app.test_workspace})
    assert started["ok"] is True


def stop(app: Any) -> None:
    app.lifecycle_down({"target": NAME, "agentsOnly": True})
    assert not any(row.running for row in _rows(app, NAME))


def document(app: Any) -> dict[str, Any]:
    return app.handle("agent.cell.get", {"name": NAME})["cell"]


def save(app: Any, **changes: Any) -> dict[str, Any]:
    return app.handle(
        "agent.cell.update",
        {"name": NAME, "expectedRevision": document(app)["revision"], **changes},
    )


def own_ref(app: Any) -> str:
    return str(app.agents.get(NAME).uri)


def with_member(app: Any, **fields: Any) -> dict[str, Any]:
    """The document's params with *fields* set on the Agent's own member; None removes one."""

    params = document(app)["params"]
    members = dict(params.get("cell.members") or {})
    entry = {**members.get(own_ref(app), {}), **fields}
    members[own_ref(app)] = {key: value for key, value in entry.items() if value is not None}
    return {**params, "cell.members": members}


def rename(app: Any) -> dict[str, Any]:
    return save(app, cellName="another name")


def bind_platform(app: Any) -> dict[str, Any]:
    cell = document(app)
    members = {**(cell["params"].get("cell.members") or {}), "lark-main": {"adapter": "lark-main"}}
    return save(
        app,
        members=[*cell["members"], {"ref": "lark-main", "role": "adapter"}],
        params={**cell["params"], "cell.members": members},
    )


def reconciled(app: Any, revision: int) -> None:
    """Wait until reconcile has planned *revision* and has nothing left to do."""

    cell_id = _cell(app, NAME)[2].cell_id

    def settled() -> bool:
        snapshot = app._cell_reconcile_coordinator.snapshot(cell_id)
        return (
            snapshot is not None
            and snapshot.revision >= revision
            and all(member.phase.value not in {"starting", "stopping"} for member in snapshot.members)
        )

    wait_until(settled, timeout=10.0)


def claude_with_default_rules(app: Any) -> None:
    start(app, "claude")
    wait_until(
        lambda: (member := _member(app, _cell(app, NAME)[2].cell_id)) is not None
        and member.policy_digest is not None,
        timeout=10.0,
    )
    assert {key: document(app)["params"]["cell.members"][own_ref(app)][key] for key in ("allow", "deny")} == (
        default_rules()
    )


def switched_from_claude(app: Any, harness: str) -> None:
    claude_with_default_rules(app)
    stop(app)
    start(app, harness)


def running(app: Any) -> list[str]:
    return [row.harness_id for row in _rows(app, NAME) if row.running]


def launched_rules(launcher: Any) -> dict[str, object] | None:
    return launcher.launches[-1][1]


__all__ = [
    "NAME", "OWN_DENY", "SEEDED_BEFORE", "UNSUPPORTED", "bind_platform", "claude_with_default_rules", "default_rules",
    "document", "launched_rules", "own_ref", "reconciled", "rename", "running",
    "save", "start", "stop", "switched_from_claude", "with_member",
]
