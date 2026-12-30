# Decisions (#2464, 2026-12-25):
# - An Agent that must finish work is a real Pi in a terminal of the daemon's private hc. Only its model is scripted, so
#   the notice, harness_read, workflow_complete and workflow_fail all go the way they go in production.
# - The model acts on what harness_read returned and on nothing else. The typed line only makes it read. So a work step
#   that completes proves that the Agent itself received the message.
# - What it does with a message depends on the receiving Agent and on the task, both of which harness_read returns. An
#   Agent in ``left_alone`` reads its messages and does nothing, because the scenario acts under its session itself.
# - A workflow message without a step, such as the notice before a repeated step, gets no reply.
# - It answers each request once, also when the tool refused, so a refusal shows as the timeout of the scenario.
# - The session of an Agent is the ``sessionRef`` that ``agent start --json`` prints. Nothing has to record it.
# - A machine without Pi or Magpie is BLOCKED and never a pass. hc is the daemon's own pinned one.
"""Real Pi Agents that finish workflow steps, answering through a scripted model on this machine."""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _daemon_runner import IsolatedDaemon  # noqa: E402
from _fake_provider import FakeProvider, _available_tool  # noqa: E402
from _model_gateway_fixture import MAGPIE_ENV  # noqa: E402
from _terminal_agents import (  # noqa: E402
    ScriptedModel,
    configure_model,
    connector_row,
    git_workspace,
    launch,
    missing_programs,
    stage_private_hc,
)

FAIL_TASK = "fixture:turn-fail"
_STEP = re.compile(r"graphId (\S+), nodeId (\S+), requestId (\S+) and reasonRef")
_Call = tuple[str, dict[str, Any], str | None]


def missing_prerequisites(*programs: str) -> list[str]:
    """What this machine lacks to run a Pi Agent and *programs*; the caller reports it as BLOCKED."""

    missing = [f"{name} is not on PATH" for name in missing_programs(("pi", *programs))]
    if not os.environ.get(MAGPIE_ENV, "").strip():
        missing.append(f"{MAGPIE_ENV} names no Magpie")
    return missing


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    parts = content if isinstance(content, list) else []
    return "\n".join(str(part.get("text", "")) for part in parts if isinstance(part, dict))


def _read_messages(text: str) -> list[dict[str, Any]]:
    """The messages of one harness_read answer; empty for any other tool answer."""

    start = text.find("{")
    if start < 0:
        return []
    try:
        value, _end = json.JSONDecoder().raw_decode(text, start)
    except ValueError:
        return []
    items = value.get("items") if isinstance(value, dict) else None
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


class WorkingModel(FakeProvider):
    """Reads when the daemon typed its line, then completes, fails or answers each message once.

    ``calls`` holds each tool call with its arguments and the address of the Agent that received the message.
    """

    def __init__(self) -> None:
        from mobe.core.app.terminals.notices import NOTICE

        super().__init__(reply="handled")
        self._notice = NOTICE
        self.left_alone: set[str] = set()
        self.calls: list[tuple[str, dict[str, Any], str]] = []
        self.not_offered: list[str] = []
        self._received: dict[str, dict[str, Any]] = {}

    def received(self, address: str) -> list[dict[str, Any]]:
        """The messages, with their bodies, that harness_read returned to the Agent at *address*."""

        return [item for item in list(self._received.values()) if item.get("to") == address]

    def next_call(self, body: object, *, reply: str | None = None) -> _Call | None:
        del reply
        wanted = self._decide(body)
        if wanted is None:
            return None
        name, arguments, receiver = wanted
        tool = _available_tool(body, name)
        if tool is None:
            self.not_offered.append(name)
            return None
        self.calls.append((name, arguments, receiver))
        return tool[0], arguments, tool[1]

    def _decide(self, body: object) -> tuple[str, dict[str, Any], str] | None:
        messages = body.get("messages") if isinstance(body, dict) else None
        if not isinstance(messages, list):
            return None
        typed = read = -1
        done: list[str] = []
        received: dict[str, dict[str, Any]] = {}
        for index, message in enumerate(messages):
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                if str(function.get("name", "")).endswith("harness_read"):
                    read = index
                done.append(str(function.get("arguments") or ""))
            if message.get("role") == "user" and self._notice in _text(message.get("content")):
                typed = index
            if message.get("role") == "tool":
                for item in _read_messages(_text(message.get("content"))):
                    received[str(item.get("messageId"))] = item
        self._received.update(received)
        if typed > read:
            return "harness_read", {}, ""
        answered = "\n".join(done)
        for message_id, item in received.items():
            call = self._answer(message_id, item)
            if call is not None and str(call[1].get("requestId") or message_id) not in answered:
                return *call, str(item.get("to") or "")
        return None

    def _answer(self, message_id: str, item: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
        if item.get("to") in self.left_alone:
            return None
        text = str(item.get("body") or "")
        step = _STEP.search(text)
        if step is not None:
            graph, node, request = step.groups()
            target = {"graphId": graph, "nodeId": node, "requestId": request}
            if text.startswith(FAIL_TASK):
                return "workflow_fail", {**target, "reasonRef": f"failed:{node}"}
            return "workflow_complete", {**target, "reasonRef": f"output:{node}", "outputText": f"finished {node}"}
        if item.get("intent") != "request" or str(item.get("conversationId") or "").startswith("pac-"):
            return None
        return "harness_reply", {"messageId": message_id, "summary": self.reply, "message": self.reply}


@contextmanager
def working_model(daemon: IsolatedDaemon) -> Iterator[WorkingModel]:
    """Offer the scripted model to *daemon*'s Agents under ``ScriptedModel.name``; enter before the daemon starts."""

    with WorkingModel() as provider, ScriptedModel(daemon, provider):
        stage_private_hc(daemon)
        yield provider


def create_worker(daemon: IsolatedDaemon, name: str) -> str:
    """Create a Pi Agent and return its address."""

    return daemon.command("agent", "create", "--name", name, "--preferred-harness", "pi", "--json")["agent"]["uri"]


def start_worker(daemon: IsolatedDaemon, name: str, workspace: Path) -> str:
    """Start a created Agent on the scripted model in a terminal and return its session reference."""

    git_workspace(workspace)
    configure_model(daemon, "pi", name, ScriptedModel.name)
    session = launch(daemon, "pi", name, workspace).get("sessionRef")
    if not isinstance(session, str) or not session:
        raise AssertionError(f"the start of {name} returned no session")
    return session


def worker_pid(daemon: IsolatedDaemon, name: str) -> int:
    pid = connector_row(daemon, "pi", name).get("pid")
    if type(pid) is not int:
        raise AssertionError(f"{name} has no running program")
    return pid


__all__ = [
    "FAIL_TASK",
    "WorkingModel",
    "create_worker",
    "missing_prerequisites",
    "start_worker",
    "worker_pid",
    "working_model",
]
