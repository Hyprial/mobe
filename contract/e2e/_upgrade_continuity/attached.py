"""An Agent the old version registered with ``mobe agent attach`` survives the upgrade (#2992).

The new version has no such command.  The Agent keeps its id and its waiting
message, still receives, and is never started by the daemon.
"""

from __future__ import annotations

import subprocess
from typing import Any

NAME = "attached-earlier"


def register(_entry: dict[str, Any], /, executable, env, sender: str) -> dict[str, Any] | None:
    """Register it on the old version with one waiting message; None if that version cannot."""

    probe = subprocess.run(
        [str(executable), "agent", "attach", "--help"],
        env=env, text=True, capture_output=True, timeout=30, check=False,
    )
    if probe.returncode != 0:
        return None
    attached = _entry['mobe'](executable, ["agent", "attach", NAME, "--json"], env)
    sent = _entry['mobe'](executable, [
        *_entry['message_send_command'](executable, env), "--from", sender, "--to", str(attached["actor"]),
        *_entry['message_summary_args'](executable, env, "before"), "sent before the upgrade", "--json",
    ], env)
    return {"agentId": str(attached["agentId"]), "messages": {str(sent["messageId"]): "sent before the upgrade"}}


def others(kept: dict[str, Any] | None, message_ids: list[str]) -> list[str]:
    """The node's waiting messages without this Agent's."""

    return [item for item in message_ids if kept is None or item not in kept["messages"]]


def require_kept(_entry: dict[str, Any], /, state, kept: dict[str, Any]) -> str:
    """The same Agent, nothing running for it, exactly its messages waiting; its address."""

    rows = [row for row in _entry['ipc'](state, "agent.list", {})["agents"] if row["actor"] == NAME]
    if len(rows) != 1 or rows[0]["agentId"] != kept["agentId"]:
        raise AssertionError(f"the attached Agent changed identity: {rows}")
    if rows[0]["status"] != "offline" or rows[0].get("sessionId") is not None:
        raise AssertionError(f"the daemon runs an Agent nobody started: {rows[0]}")
    actor = str(rows[0]["uri"])
    shown = _entry['ipc'](state, "message.query", {"actor": actor, "view": "inbox"})["entries"]
    texts = {row["messageId"]: row["message"] for row in shown}
    if texts != kept["messages"]:
        raise AssertionError(f"the attached Agent's inbox changed: {texts}")
    return actor


def send_another(_entry: dict[str, Any], /, executable, env, state, sender: str, kept: dict[str, Any]) -> None:
    """A message to it waits beside the old one and does not start it."""

    actor = require_kept(_entry, state, kept)
    sent = _entry['mobe'](executable, [
        "message", "send", "--from", sender, "--to", actor, "--summary", "after", "sent after the upgrade", "--json",
    ], env)
    kept["messages"][str(sent["messageId"])] = "sent after the upgrade"
    require_kept(_entry, state, kept)
