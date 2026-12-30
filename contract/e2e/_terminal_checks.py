# Decisions (#2464, 2026-12-25):
# - E2E-006 and E2E-012 ask the same questions of an Agent in a terminal, so the questions live here once.
# - A check whose precondition failed is BLOCKED, never a pass and never a second failure.
# - The program may be the same process after a daemon restart, because its terminal does not belong to the daemon.
#   Both process numbers are printed; what must hold is the session and one more answer.
# - A command line can carry the Agent's instructions, so only the missing arguments are ever printed.
"""What one Agent in a terminal must do: start, answer, and go on after a daemon restart."""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _daemon_runner import IsolatedDaemon  # noqa: E402
from _diagnostic_text import clip, one_line  # noqa: E402
from _terminal_agents import (  # noqa: E402
    REPLY_TIMEOUT_SECONDS,
    configure_model,
    connector_row,
    desired_row,
    git_workspace,
    program_folder,
    launch,
    wait_until,
    worker_log_tail,
)

AGENT_CHECKS = (
    "launch", "ps-running", "desired-state", "message-reply", "restart-restore", "same-session", "recover-roundtrip",
)
RUNNING_TIMEOUT_SECONDS = 120.0
SESSION_TIMEOUT_SECONDS = 30.0
Step = tuple[str, Callable[[], str]]


class Report:
    def __init__(self, scenario: str, title: str) -> None:
        self.scenario, self.title = scenario, title
        self.counts = {"PASS": 0, "FAIL": 0, "BLOCKED": 0}

    def add(self, status: str, check: str, detail: str) -> None:
        self.counts[status] += 1
        print(f"RESULT {status} {self.scenario} {check} {clip(one_line(detail))}", flush=True)

    def block(self, checks: Sequence[str], reason: str) -> None:
        for check in checks:
            self.add("BLOCKED", check, reason)

    def run(self, prefix: str, steps: Sequence[Step], *, independent: Sequence[str] = ()) -> bool:
        """Run *steps* in order. A failure blocks the steps after it, except when its name is in *independent*."""

        passed = True
        for index, (name, step) in enumerate(steps):
            try:
                detail = step()
            except Exception as error:  # noqa: BLE001 - every failure of a step is its result
                self.add("FAIL", f"{prefix}.{name}", f"{type(error).__name__}: {error}")
                passed = False
                if name not in independent:
                    self.block([f"{prefix}.{later}" for later, _ in steps[index + 1:]], f"{prefix}.{name} failed")
                    return False
            else:
                self.add("PASS", f"{prefix}.{name}", detail)
        return passed

    def exit_code(self) -> int:
        overall = next((status for status in ("FAIL", "BLOCKED") if self.counts[status]), "PASS")
        summary = " ".join(f"{status.lower()}={count}" for status, count in self.counts.items())
        print(f"RESULT {overall} {self.scenario} {self.title} {summary}", flush=True)
        return {"FAIL": 1, "BLOCKED": 2, "PASS": 0}[overall]


def pending(daemon: IsolatedDaemon, actor: str) -> list[dict[str, Any]]:
    rows = daemon.request("message.pending.list", {"actor": actor}).get("messages", [])
    return [row for row in rows if isinstance(row, dict)]


def roundtrip(daemon: IsolatedDaemon, sender: str, to: str, prompt: str, conversation: str) -> str:
    """Send *prompt* and return the text of the one reply that the program itself gave with ``harness_reply``."""

    sent = daemon.command(
        "message", "send", "--from", sender, "--to", to, "--conversation", conversation, "--summary", prompt, prompt,
        "--json",
    )
    request = sent.get("messageId")
    if sent.get("ok") is not True or not isinstance(request, str):
        raise AssertionError(f"the message was not accepted: {sent}")

    def answers() -> list[dict[str, Any]]:
        return [
            row for row in pending(daemon, sender)
            if row.get("conversationId") == conversation and row.get("messageId") != request
        ]

    replies = wait_until(answers, f"{to} to answer {conversation}", timeout=REPLY_TIMEOUT_SECONDS)
    expected = str(uuid5(NAMESPACE_URL, f"mobe:reply:{request}"))
    if [row.get("messageId") for row in replies] != [expected]:
        raise AssertionError(f"expected the one harness_reply {expected} to {request}: {replies}")
    if daemon.command("message", "ack", "--from", sender, expected, "--json").get("acknowledged") is not True:
        raise AssertionError(f"the reply {expected} was not acknowledged")
    return str(replies[0].get("summary") or "")


def process_command(pid: int) -> str:
    found = subprocess.run(
        ["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=10, check=False
    )
    if found.returncode != 0 or not found.stdout.strip():
        raise AssertionError(f"no process {pid}")
    return found.stdout.strip()


def require_arguments(command: str, expected: Sequence[str]) -> None:
    missing = [argument for argument in expected if argument not in command]
    if missing:
        raise AssertionError(f"the program was started without {missing}")


@dataclass
class AgentUnderTest:
    daemon: IsolatedDaemon
    sender: str
    harness: str
    name: str
    nickname: str
    workspace: Path
    model: str
    args: tuple[str, ...] = ()
    pid: int = 0
    session: str = ""
    nonces: list[str] = field(default_factory=list)

    def steps(self) -> tuple[Step, ...]:
        return (
            ("launch", self.start),
            ("ps-running", self.running),
            ("desired-state", self.saved),
            ("message-reply", self.answers),
            ("restart-restore", self.restart),
            ("same-session", self.same_session),
            ("recover-roundtrip", self.answers),
        )

    def start(self) -> str:
        self.daemon.command("agent", "create", "--name", self.name, "--preferred-harness", self.harness, "--json")
        self.workspace = program_folder(
            Path(self.daemon.env["MOBE_HOME"]), self.harness, self.name, self.workspace
        )
        if not self.workspace.exists():
            git_workspace(self.workspace)
        configure_model(self.daemon, self.harness, self.name, self.model)
        launch(self.daemon, self.harness, self.name, self.workspace, nickname=self.nickname, args=self.args)
        return f"{self.harness} runs in a terminal with model={self.model}"

    def running(self) -> str:
        def program() -> int:
            row = connector_row(self.daemon, self.harness, self.name)
            return int(row.get("pid") or 0) if row.get("running") is True else 0

        before = self.pid
        self.pid = wait_until(program, f"{self.harness} to run", timeout=RUNNING_TIMEOUT_SECONDS)
        process_command(self.pid)
        return f"pid={self.pid}" + (f" (before the daemon restart: {before})" if before else "")

    def saved(self) -> str:
        row = desired_row(self.daemon, self.harness, self.name)
        expected = {
            "nickname": self.nickname, "cwd": str(self.workspace.resolve()), "headless": False,
            "ownership": "managed", "args": list(self.args), "modelProvider": None, "model": self.model, "status": None,
        }
        wrong = {key: row.get(key) for key, value in expected.items() if row.get(key) != value}
        if wrong or not isinstance(row.get("modelBinding"), dict):
            raise AssertionError(f"saved start settings differ: {wrong}, binding={row.get('modelBinding')!r}")
        return f"model={self.model} args={list(self.args)}"

    def answers(self) -> str:
        nonce = f"N{time.time_ns()}"
        marker = f"E2E_{self.harness.upper()}_{nonce}"
        self.nonces.append(nonce)
        conversation = f"resident-{self.harness}-{time.time_ns()}"
        try:
            text = roundtrip(
                self.daemon, self.sender, self.nickname, f"Reply with exactly {marker} and nothing else.", conversation
            )
        except AssertionError as error:
            raise AssertionError(f"{error}; worker log: {worker_log_tail(self.daemon, self.name)}") from error
        if marker not in text:
            raise AssertionError(f"the reply lacks {marker}: {text[:200]!r}")
        session = wait_until(
            lambda: desired_row(self.daemon, self.harness, self.name).get("sessionRef"),
            f"the daemon to know the session of {self.harness}", timeout=SESSION_TIMEOUT_SECONDS,
        )
        if self.session and session != self.session:
            raise AssertionError(f"the session changed: {self.session} -> {session}")
        self.session = session
        return f"conversation={conversation} one harness_reply, acknowledged; session={session}"

    def restart(self) -> str:
        self.daemon.stop()
        self.daemon.wait_stopped()
        self.daemon.start()
        return self.running()

    def same_session(self) -> str:
        kept = desired_row(self.daemon, self.harness, self.name).get("sessionRef")
        if kept != self.session:
            raise AssertionError(f"the session changed over the daemon restart: {self.session} -> {kept}")
        return f"session={kept}"
