"""Self-test of the edge.api application port gate (design: application-port-2026-12-20 section 5)."""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from scripts.ci import check_application_port as gate

API = "src/mobe/core/edge/api"


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def commit(root: Path) -> str:
    git(root, "add", "-A")
    git(root, "commit", "-q", "--allow-empty", "-m", "c")
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    write(tmp_path, f"{API}/__init__.py", "")
    return tmp_path


def found(root: Path, body: str) -> Counter:
    write(root, f"{API}/handler.py", body)
    return Counter({(name, kind): count for (_path, name, kind), count in gate.scan(root).items()})


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("def f(app):\n    return app._ipc_ping()\n", {("_ipc_ping", "attribute"): 1}),
        ("def f(app):\n    app._flag = 1\n", {("_flag", "attribute"): 1}),
        ("class H:\n    def f(self):\n        return self._app._x\n", {("_x", "attribute"): 1}),
        ("def f(ctx):\n    return ctx.application._x\n", {("_x", "attribute"): 1}),
        ("def f(app):\n    return getattr(app, '_inbox', None)\n", {("_inbox", "string"): 1}),
        ("def f(app):\n    return hasattr(app, 'mobile_expose')\n", {("mobile_expose", "string"): 1}),
        ("def f(daemon_app):\n    setattr(daemon_app, 'x', 1)\n", {("x", "string"): 1}),
        ("def f(app):\n    delattr(app, 'x')\n", {("x", "string"): 1}),
        ("def f(app, n):\n    return getattr(app, n)\n", {("getattr", "dynamic"): 1}),
        ("def f(app):\n    return vars(app)\n", {("vars", "dynamic"): 1}),
        ("def f(app):\n    return app.__dict__\n", {("__dict__", "dynamic"): 1}),
        ("import operator\n\ndef f(app):\n    return operator.attrgetter('_x')(app)\n", {("attrgetter", "dynamic"): 1}),
        ("from operator import methodcaller\n\ndef f(app):\n    return methodcaller('_x')(app)\n", {("methodcaller", "dynamic"): 1}),
    ],
)
def test_each_access_form_is_counted(repo: Path, body: str, expected: dict) -> None:
    assert found(repo, body) == Counter(expected)


@pytest.mark.parametrize(
    "body",
    [
        "def f(app):\n    return app.ipc_ping()\n",
        "def f(app):\n    return app.__class__\n",
        "def f(other):\n    return other._x\n",
        "def f(other):\n    return getattr(other, '_x')\n",
        "def f(app):\n    return vars()\n",
    ],
)
def test_non_app_or_public_access_is_not_counted(repo: Path, body: str) -> None:
    assert found(repo, body) == Counter()


def test_port_annotation_marks_any_name_as_a_receiver(repo: Path) -> None:
    write(repo, f"{API}/ports/routine.py", "from typing import Protocol\n\nclass RoutinePort(Protocol):\n    pass\n")
    body = (
        "def f(svc: 'RoutinePort', other: int):\n    svc._x\n    other._y\n"
        "def g():\n    port: RoutinePort = make()\n    return port._z\n"
        "def h(svc):\n    return svc._w\n"
    )
    assert found(repo, body) == Counter({("_x", "attribute"): 1, ("_z", "attribute"): 1})


def test_ports_package_itself_is_not_scanned(repo: Path) -> None:
    write(repo, f"{API}/ports/routine.py", "def f(app):\n    return app._x\n")
    assert gate.scan(repo) == Counter()


def ledger(root: Path, rows: Counter) -> None:
    write(root, gate.BASELINE_RELATIVE_PATH, gate.render(rows))


def key(name: str, kind: str = "attribute") -> tuple[str, str, str]:
    return f"{API}/handler.py", name, kind


def kinds(report: dict) -> list[str]:
    return [violation["kind"] for violation in report["violations"]]


def test_dynamic_access_fails_even_with_a_ledger_row(repo: Path) -> None:
    write(repo, f"{API}/handler.py", "def f(app, n):\n    return getattr(app, n)\n")
    ledger(repo, Counter())
    report = gate.check(repo, repo / gate.BASELINE_RELATIVE_PATH, None)
    assert kinds(report) == ["dynamic-access"]
    with pytest.raises(ValueError):
        gate._ledger({"schema": 1, "entries": [{"path": "p", "name": "getattr", "kind": "dynamic", "count": 1}]})


def test_access_above_the_ledger_fails_and_a_shrunk_scan_is_stale(repo: Path) -> None:
    write(repo, f"{API}/handler.py", "def f(app):\n    app._a()\n    app._a()\n")
    ledger(repo, Counter({key("_a"): 1, key("_gone"): 1}))
    report = gate.check(repo, repo / gate.BASELINE_RELATIVE_PATH, None)
    assert kinds(report) == ["new-access", "stale-ledger-row"]


def test_first_enablement_needs_the_exact_scan(repo: Path) -> None:
    base = commit(repo)
    write(repo, f"{API}/handler.py", "def f(app):\n    app._a()\n")
    ledger(repo, Counter({key("_a"): 1}))
    assert gate.check(repo, repo / gate.BASELINE_RELATIVE_PATH, base)["status"] == "PASS"
    ledger(repo, Counter({key("_a"): 2}))
    report = gate.check(repo, repo / gate.BASELINE_RELATIVE_PATH, base)
    assert "first-ledger-mismatch" in kinds(report)


def test_adding_a_violation_with_its_ledger_row_fails_against_the_base(repo: Path) -> None:
    write(repo, f"{API}/handler.py", "def f(app):\n    app._a()\n")
    ledger(repo, Counter({key("_a"): 1}))
    base = commit(repo)
    write(repo, f"{API}/handler.py", "def f(app):\n    app._a()\n    app._b()\n")
    ledger(repo, Counter({key("_a"): 1, key("_b"): 1}))
    report = gate.check(repo, repo / gate.BASELINE_RELATIVE_PATH, base)
    assert kinds(report) == ["ledger-growth"]
    assert report["violations"][0]["name"] == "_b"


def test_prune_writes_the_minimum_and_refuses_growth(repo: Path) -> None:
    write(repo, f"{API}/handler.py", "def f(app):\n    app._a()\n    app._b()\n")
    ledger(repo, Counter({key("_a"): 1, key("_b"): 1}))
    base = commit(repo)
    write(repo, f"{API}/handler.py", "def f(app):\n    app._a()\n")
    assert gate.write_pruned(repo, repo / gate.BASELINE_RELATIVE_PATH, base) == 0
    assert gate.load_ledger(repo / gate.BASELINE_RELATIVE_PATH) == Counter({key("_a"): 1})
    write(repo, f"{API}/handler.py", "def f(app):\n    app._a()\n    app._c()\n")
    assert gate.write_pruned(repo, repo / gate.BASELINE_RELATIVE_PATH, base) == 1


def test_prune_to_empty_still_rejects_a_fresh_private_access(repo: Path) -> None:
    handler = f"{API}/handler.py"
    baseline = repo / gate.BASELINE_RELATIVE_PATH
    write(repo, handler, "def f(app):\n    app._a()\n")
    ledger(repo, Counter({key("_a"): 1}))
    base = commit(repo)

    write(repo, handler, "def f(app):\n    app.public()\n")
    assert gate.write_pruned(repo, baseline, base) == 0
    assert json.loads(baseline.read_text(encoding="utf-8"))["entries"] == []
    assert gate.check(repo, baseline, base)["status"] == "PASS"
    empty_base = commit(repo)

    write(repo, handler, "def f(app):\n    app._fresh()\n")
    report = gate.check(repo, baseline, empty_base)
    assert kinds(report) == ["new-access"]
    assert report["violations"][0]["name"] == "_fresh"
    assert gate.write_pruned(repo, baseline, empty_base) == 1
    assert gate.load_ledger(baseline) == Counter()


@pytest.mark.parametrize("ref", ["origin/dev", "HEAD", "abc123", "0" * 39])
def test_base_ref_must_be_a_full_sha(repo: Path, ref: str) -> None:
    with pytest.raises(ValueError):
        gate.load_base_ledger(repo, ref)


def test_committed_ledger_matches_the_repository_scan() -> None:
    root = Path(gate.__file__).resolve().parents[2]
    allowed = gate.load_ledger(root / gate.BASELINE_RELATIVE_PATH)
    current = gate.scan(root)
    assert not [k for k in current if k[2] == "dynamic"]
    assert +allowed == +Counter({k: v for k, v in current.items() if k[2] != "dynamic"})
    assert json.loads((root / gate.BASELINE_RELATIVE_PATH).read_text())["schema"] == 1


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("def f(app):\n    daemon = app\n    return daemon._x\n", {("_x", "attribute"): 1}),
        ("def f(app):\n    a = app\n    b = a\n    return b._y\n", {("_y", "attribute"): 1}),
        ("def f(app):\n    d = app\n    return getattr(d, '_inbox')\n", {("_inbox", "string"): 1}),
        ("class H:\n    def f(self):\n        d = self._app\n        return d._z\n", {("_z", "attribute"): 1}),
        ("def f(app, other):\n    d = app\n    d = other\n    return d._x\n", {}),
        ("def f(app):\n    d = app\n\n\ndef g(d):\n    return d._x\n", {}),
    ],
)
def test_a_simple_alias_of_a_receiver_is_a_receiver_in_its_scope(repo: Path, body: str, expected: dict) -> None:
    assert found(repo, body) == Counter(expected)


def test_port_typed_and_receiver_valued_instance_attributes_are_receivers(repo: Path) -> None:
    write(repo, f"{API}/ports/routine.py", "from typing import Protocol\n\nclass RoutinePort(Protocol):\n    pass\n")
    body = (
        "class A:\n"
        "    def __init__(self, port):\n        self._svc: RoutinePort = port\n"
        "    def f(self):\n        return self._svc._x\n"
        "class B:\n"
        "    _port: 'RoutinePort'\n"
        "    def f(self):\n        return self._port._y\n"
        "class C:\n"
        "    def __init__(self, app):\n        self._daemon = app\n"
        "    def f(self):\n        return self._daemon._z\n"
        "class D:\n"
        "    def f(self, other):\n        return self._svc._w, other._svc._v\n"
    )
    assert found(repo, body) == Counter({("_x", "attribute"): 1, ("_y", "attribute"): 1, ("_z", "attribute"): 1})
