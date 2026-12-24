"""Negative controls for the rule that serving never waits for an Agent."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import textwrap

import pytest


ROOT = Path(__file__).resolve().parents[4]
SPEC = importlib.util.spec_from_file_location(
    "ready_path_gate", ROOT / "scripts/ci/check_network_reachability.py"
)
assert SPEC is not None and SPEC.loader is not None
GATE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = GATE
SPEC.loader.exec_module(GATE)

STARTUP = """
import threading
from mobe.core.app.terminals.members import member_supervisor


class _StartupMixin:
    def run(self):
        self._startup_step("state", self._load_state)
        try:
            self._start_restore_thread()
        except BaseException:
            self._harnesses.stop()
            raise
        self._serve()
        self._harnesses.status()

    def _load_state(self):
        {load}

    def _start_restore_thread(self):
        threading.Thread(target=self._open_gate_then_restore).start()
        threading.Thread(target=self._catch_up).start()

    def _catch_up(self):
        self._harnesses.start("a")

    def _open_gate_then_restore(self, step):
        step("harness", self._register)
        {gate}
        self._restore_done.set()
        self._restore_in_background()

    def _register(self):
        self._harnesses.{register}(())

    def _helper(self):
        self._lark_client.start("chat")

    def _restore_in_background(self):
        self._harnesses.restore(())
"""


def _tree(root: Path, *, load="pass", gate="pass", register="register_restore", text=STARTUP) -> Path:
    sources = {
        "application/startup.py": text.format(load=load, gate=gate, register=register),
        "terminals/members.py": "def member_supervisor():\n    pass\n",
        "terminals/client/rpc.py": "class HcClient:\n    def call(self):\n        pass\n",
    }
    for name, source in sources.items():
        path = root / "src/mobe/core/app" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source), encoding="utf-8")
    return root


def _uses(report) -> list[str]:
    return [row["use"] for row in report["violations"] if row["kind"] == "ready-path-waits"]


def test_work_after_the_gate_or_on_another_thread_is_allowed(tmp_path: Path) -> None:
    report = GATE.scan_ready_path(_tree(tmp_path))

    assert report["status"] == "PASS", report["violations"]


@pytest.mark.parametrize(
    ("line", "use"),
    [
        ("self._harnesses.restore(())", "_harnesses.restore"),
        ("self._harnesses.restore_result('batch')", "_harnesses.restore_result"),
        ("self._lifecycle_manager.wait('operation', 60)", "_lifecycle_manager.wait"),
        ("self._helper()", "_lark_client.start"),
        ("step('adapters', self._helper)", "_lark_client.start"),
        ("step('adapters', lambda: self._helper())", "_lark_client.start"),
        ("step('adapters', operation=self._helper)", "_lark_client.start"),
        ("port = self._harnesses; port.restore(())", "_harnesses.restore"),
        ("getattr(self._harnesses, 'restore')(())", "_harnesses.restore"),
        ("member_supervisor()", "mobe.core.app.terminals.members.member_supervisor"),
        (
            "from mobe.core.app.terminals.client.rpc import HcClient; HcClient()",
            "mobe.core.app.terminals.client.rpc.HcClient",
        ),
        ("self.agent_request('agent.destroy', {{}})", "agent_request(agent.destroy)"),
    ],
)
@pytest.mark.parametrize("where", ["load", "gate"])
def test_waiting_for_an_agent_before_serving_fails(
    tmp_path: Path, where: str, line: str, use: str
) -> None:
    report = GATE.scan_ready_path(_tree(tmp_path, **{where: line.replace("{{}}", "{}")}))

    assert report["status"] == "FAIL"
    assert _uses(report) == [use]


@pytest.mark.parametrize(
    "early",
    [
        "threading.Timer(1, lambda: self._restore_done.set())",
        "def late():\n            self._restore_done.set()",
        "if step is None:\n            self._restore_done.set()",
        "for _ in ():\n            self._restore_done.set()",
    ],
)
def test_a_gate_that_may_not_open_yet_does_not_end_the_path(tmp_path: Path, early: str) -> None:
    report = GATE.scan_ready_path(_tree(tmp_path, gate=f"{early}\n        self._helper()"))

    assert _uses(report) == ["_lark_client.start"]


def test_a_wait_on_the_line_that_opens_the_gate_is_found(tmp_path: Path) -> None:
    text = STARTUP.replace("self._restore_done.set()", "self._helper(); self._restore_done.set()")

    assert _uses(GATE.scan_ready_path(_tree(tmp_path, text=text))) == ["_lark_client.start"]


@pytest.mark.parametrize(("end", "uses"), [("pass", ["_lark_client.start"]), ("raise", [])])
def test_a_failure_before_the_gate_opens_is_followed(tmp_path: Path, end: str, uses) -> None:
    text = STARTUP.replace(
        "        self._restore_done.set()\n",
        "        try:\n            self._restore_done.set()\n"
        f"        except OSError:\n            self._helper()\n            {end}\n",
    )

    assert _uses(GATE.scan_ready_path(_tree(tmp_path, text=text))) == uses


def test_an_except_block_that_carries_on_is_followed(tmp_path: Path) -> None:
    text = STARTUP.replace("            raise\n", "            self._helper()\n")

    assert _uses(GATE.scan_ready_path(_tree(tmp_path, text=text))) == [
        "_harnesses.stop", "_lark_client.start",
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"register": "restore"},
        {"text": STARTUP.replace("def run(", "def start(")},
        {"text": STARTUP.replace("self._serve()", "self._accept()")},
        {"text": STARTUP.replace("self._restore_done.set()", "self._open()")},
    ],
)
def test_the_rule_fails_when_it_can_no_longer_follow_startup(tmp_path: Path, change) -> None:
    report = GATE.scan_ready_path(_tree(tmp_path, **change))

    assert "ready-path-not-followed" in {row["kind"] for row in report["violations"]}


def test_the_repository_serves_without_waiting_for_an_agent() -> None:
    report = GATE.scan_ready_path(ROOT)

    assert report["status"] == "PASS", report["violations"]
    assert report["functionsFollowed"] > 100
