"""Self-test of the edge.api application port gate (design: application-port-2026-12-20 section 5)."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from scripts.ci import check_application_port as gate

API = "src/mobe/core/edge/api"


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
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


def test_gate_fails_when_no_files_are_scanned(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(tmp_path, f"{API}/ports/routine.py", "from typing import Protocol\n\nclass RoutinePort(Protocol):\n    pass\n")

    assert gate.main(["--root", str(tmp_path)]) == 1
    assert json.loads(capsys.readouterr().out) == {
        "status": "FAIL", "scanned_files": 0, "occurrences": 0, "violations": [],
        "errors": [f"No Python files scanned under {API} (excluding ports)"],
    }


@pytest.mark.parametrize("ports_folder", [True, False], ids=["no-classes", "no-folder"])
def test_gate_fails_when_no_port_classes_are_found(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], ports_folder: bool,
) -> None:
    write(tmp_path, f"{API}/handler.py", "")
    if ports_folder:
        write(tmp_path, f"{API}/ports/__init__.py", "")

    assert gate.main(["--root", str(tmp_path)]) == 1
    assert json.loads(capsys.readouterr().out) == {
        "status": "FAIL", "scanned_files": 1, "occurrences": 0, "violations": [],
        "errors": [f"No port classes found under {API}/ports"],
    }


@pytest.mark.parametrize(
    ("body", "name", "kind", "count"),
    [
        ("app._private(); app._private()", "_private", "attribute", 2),
        ("getattr(app, 'public')", "public", "string", 1),
        ("getattr(app, name)", "getattr", "dynamic", 1),
    ],
)
def test_gate_rejects_each_kind_with_the_workflow_option(
    repo: Path, capsys: pytest.CaptureFixture[str], body: str, name: str, kind: str, count: int
) -> None:
    path = f"{API}/handler.py"
    write(repo, path, f"def f(app, name):\n    {body}\n")
    write(repo, f"{API}/ports/routine.py", "from typing import Protocol\n\nclass RoutinePort(Protocol):\n    pass\n")
    write(repo, "scripts/ci/application-port-baseline.json", json.dumps({
        "schema": 1, "entries": [{"path": path, "name": name, "kind": kind, "count": count}],
    }))
    output = repo / "report.json"

    assert gate.main(["--root", str(repo), "--base-ref", "a" * 40, "--output", str(output)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert json.loads(output.read_text(encoding="utf-8")) == report == {
        "status": "FAIL", "scanned_files": 2, "occurrences": count,
        "violations": [{"path": path, "name": name, "kind": kind, "count": count}],
        "errors": [],
    }


def test_the_repository_passes_through_the_command_line(capsys: pytest.CaptureFixture[str]) -> None:
    assert gate.main([]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report.pop("scanned_files") > 0
    assert report == {"status": "PASS", "occurrences": 0, "violations": [], "errors": []}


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
