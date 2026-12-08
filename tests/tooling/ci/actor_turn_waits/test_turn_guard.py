"""Self-test of the runtime actor turn guard (KP-213 CI hard gate, section 4.1 table)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

from tests.support.turn_guard import _GUARD_FILE, TurnGuard
from tests.support.turn_guard.plugin import ACTIVE, configure

ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    work = tmp_path_factory.mktemp("turn-guard")
    out = work / "report.json"
    subprocess.run(
        [sys.executable, "-m", "tests.tooling.ci.actor_turn_waits.guard_scenarios", str(work / "root"), str(out)],
        cwd=ROOT, check=True, timeout=120,
    )
    return json.loads(out.read_text(encoding="utf-8"))


def _sites(report):
    return {(site["function"], site["primitive"], site["bounded"]) for site in report["sites"]}


def test_turns_are_marked_through_the_engine_hook(report):
    assert report["turns"].get("fixture-actor", 0) >= 10


def test_positive_waits_are_recorded(report):
    assert _sites(report) == {
        ("Fixture.direct", "Event.wait", True),
        ("_await_reply", "Event.wait", True),
        ("injected_wait", "Event.wait", True),
        ("Fixture._state_call", "Event.wait", True),
        ("Fixture.condition", "Condition.wait", True),
        ("Fixture.queue_wait", "Queue.get", True),
        ("Fixture.sleep", "time.sleep", True),
        ("Fixture.future_wait", "Future.result", True),
        ("Fixture.join_alive", "Thread.join", True),
        ("Fixture.popen_wait", "Popen.wait", True),
    }
    assert {site["actor"] for site in report["sites"]} == {"fixture-actor"}
    assert {site["path"] for site in report["sites"]} == {"src/mobe/fixture_turns.py"}


def test_test_double_wait_is_dropped(report):
    assert report["dropped"].get("test-double") == 1
    assert set(report["dropped"]) == {"test-double", "stdlib-handshake"}


def test_thread_start_and_submit_handshakes_are_dropped(report):
    assert report["dropped"].get("stdlib-handshake", 0) >= 2


def test_effect_lane_and_outside_waits_are_not_turns(report):
    assert report["effect_settled"] is True
    assert not any("execute" in site["function"] for site in report["sites"])


@pytest.mark.parametrize("mode", ["warn", "enforce"])
def test_unknown_mode_is_a_usage_error(monkeypatch, mode):
    monkeypatch.setenv("MOBE_TURN_GUARD", mode)
    monkeypatch.delenv("MOBE_TURN_GUARD_DIR", raising=False)
    with pytest.raises(pytest.UsageError, match="must be observe"):
        configure(object())


def test_observe_requires_an_output_directory(monkeypatch):
    monkeypatch.setenv("MOBE_TURN_GUARD", "observe")
    monkeypatch.delenv("MOBE_TURN_GUARD_DIR", raising=False)
    with pytest.raises(pytest.UsageError, match="requires MOBE_TURN_GUARD_DIR"):
        configure(object())


def test_unset_mode_installs_nothing(monkeypatch):
    monkeypatch.delenv("MOBE_TURN_GUARD", raising=False)
    monkeypatch.delenv("MOBE_TURN_GUARD_DIR", raising=False)
    before = list(ACTIVE)
    assert configure(object()) is None
    assert ACTIVE == before


@pytest.mark.parametrize(("threshold", "dropped"), [(60.0, {}), (-1.0, {"test-double": 1})])
def test_only_waits_longer_than_the_threshold_are_noted(threshold, dropped):
    guard = TurnGuard(ROOT, threshold=threshold)
    assert guard.guarded("Event.wait", True, lambda: 7) == 7
    assert dict(guard.dropped) == dropped


def _frame_chain(*links):
    namespace = {"sys": sys}
    source = "def capture():\n    return sys._getframe()\n"
    exec(compile(source, _GUARD_FILE, "exec"), namespace)
    inner = "capture"
    for index, (filename, function) in enumerate(reversed(links)):
        name = f"{function}_{index}"
        source = f"def {function}():\n    return {inner}()\n{name} = {function}\n"
        exec(compile(source, filename, "exec"), namespace)
        inner = name
    return namespace[inner]()


STDLIB = sysconfig.get_paths()["stdlib"]
PRODUCT_FILE = str(ROOT / "src" / "mobe" / "fake_product.py")
DOUBLE_FILE = str(ROOT / "tests" / "fake_double.py")
THIRD_PARTY_FILE = str(ROOT.parent / "elsewhere" / "fake_library.py")


@pytest.mark.parametrize(("links", "expected"), [
    ([(PRODUCT_FILE, "caller")], ("site", ("src/mobe/fake_product.py", "caller", 2))),
    ([(PRODUCT_FILE, "caller"), (os.path.join(STDLIB, "threading.py"), "wait")],
     ("site", ("src/mobe/fake_product.py", "caller", 2))),
    ([(PRODUCT_FILE, "caller"), (THIRD_PARTY_FILE, "call")],
     ("site", ("src/mobe/fake_product.py", "caller", 2))),
    ([(PRODUCT_FILE, "caller"), (DOUBLE_FILE, "double")], ("test-double", None)),
    ([(PRODUCT_FILE, "caller"), (os.path.join(STDLIB, "threading.py"), "start"),
      (os.path.join(STDLIB, "threading.py"), "wait")], ("stdlib-handshake", None)),
    ([(PRODUCT_FILE, "caller"), (os.path.join(STDLIB, "concurrent", "futures", "thread.py"), "submit"),
      (os.path.join(STDLIB, "threading.py"), "acquire")], ("stdlib-handshake", None)),
])
def test_classify_walks_guard_stdlib_and_third_party_frames(links, expected):
    assert TurnGuard(ROOT).classify(_frame_chain(*links)) == expected


REPEATED_CONFIGURE = """
import types
from mobe.core.engine import turn_observer
from tests.support.turn_guard import plugin
registered = {}
manager = types.SimpleNamespace(register=lambda item, name: registered.setdefault(name, item))
config = types.SimpleNamespace(pluginmanager=manager)
plugin.configure(config)
first = registered["mobe-turn-guard"]
plugin.configure(config)
def handler(message):
    return message
assert turn_observer.observe("x", handler) is not handler, "guard gone after a second configure"
assert turn_observer._wrapper == first.guard.wrap, "a second guard replaced the first"
first.pytest_sessionfinish(None)
first.pytest_unconfigure(config)
assert turn_observer.observe("x", handler) is handler, "guard left installed after unconfigure"
assert plugin.ACTIVE == [], "unconfigure left the guard active"
import os
print(len(registered), os.getpid())
"""


def test_a_repeated_configure_in_one_process_keeps_the_installed_guard(tmp_path):
    out = tmp_path / "reports"
    env = {**os.environ, "MOBE_TURN_GUARD": "observe", "MOBE_TURN_GUARD_DIR": str(out)}
    env.pop("PYTEST_XDIST_WORKER", None)
    done = subprocess.run([sys.executable, "-c", REPEATED_CONFIGURE], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    registered, pid = done.stdout.split()
    assert registered == "1"
    written = sorted(path.name for path in out.iterdir())
    assert written == [f"turn-waits-main-{pid}.json"]
    assert json.loads((out / written[0]).read_text(encoding="utf-8"))["format"] == 1
