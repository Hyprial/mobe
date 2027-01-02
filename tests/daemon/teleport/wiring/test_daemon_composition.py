"""Daemon composition starts the teleport target: purge, register, close.

The lightest fixture that holds the production registry, home and identity is
a constructed (not started) ``DaemonApplication`` with explicit temp
directories and a loopback-only listen endpoint, as in
``tests/daemon/application/composition/composition``.  Booting the full
startup graph needs a live transport and harness actors, so the startup call
site is pinned by reading the startup wiring source instead.

Contract pinned here:

- ``DaemonApplication._start_teleport_target(transport)`` builds the real
  ``RegistryTargetHost`` from the application (``node_id``, ``owner``, its
  agent registry, ``mobe_home``, and ``runtime_available(h) =
  shutil.which(h) is not None``), calls ``start_teleport_target(transport,
  host=..., mobe_home=app.mobe_home)`` and keeps the result as
  ``app._teleport_target``.
- ``DaemonApplication._start_runtime`` passes the runtime graph to
  ``_startup_finalize_runtime``, which starts the teleport target with
  ``graph.transport``.
- ``DaemonApplication._close()`` closes the teleport registration.
"""

from __future__ import annotations

import ast
import inspect
import os
import socket
from collections.abc import Callable
from pathlib import Path
from textwrap import dedent, indent
from types import CodeType

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.edge.adapters.storage.bundle_stream.interface import unpack_stream
from mobe.core.edge.adapters.transport.transport import KeySpace
from mobe.core.app.daemon_wiring import daemon_dependencies

from ..support import teleport
from ..target.support import RecordingSession, key, prepare_request, protocol

NODE = "node-teleport"
OWNER = "owner"


def _application(tmp_path: Path) -> DaemonApplication:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        endpoint = f"tcp/127.0.0.1:{probe.getsockname()[1]}"
    app = DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id=NODE,
        owner=OWNER,
        mobe_home=tmp_path / "home",
        zenoh_listen=(endpoint,),
        zenoh_connect=(),
        **daemon_dependencies(),
    )
    app.network_isolated = True
    return app


@pytest.fixture
def app(tmp_path: Path, request) -> DaemonApplication:
    application = _application(tmp_path)

    def close() -> None:
        application._close()
        application._close_home_lease()

    request.addfinalizer(close)
    return application


def _prepare(service, operation_id: str, **overrides) -> dict:
    k = key("prepare", operation_id, node=NODE)
    request = prepare_request(operation_id, **{"target_node": NODE, "owner": OWNER, **overrides})
    replies = service.handle_query(k, protocol().encode_prepare_request(request))
    assert len(replies) == 1
    assert replies[0][0] == k
    return teleport().decode_reply(replies[0][1]).header


def test_start_purges_staging_and_registers_the_handler(app: DaemonApplication) -> None:
    root = teleport().staging_root(app.mobe_home, app.state_dir)
    (root / "op-stale").mkdir(parents=True)
    (root / "op-stale" / "stream").write_bytes(b"left by a previous daemon")
    session = RecordingSession()
    app._start_teleport_target(session)
    assert list(root.iterdir()) == []
    assert [declared for declared, _handler in session.declared] == [
        KeySpace().agent_teleport_all(NODE)
    ]
    assert app._teleport_target.registration is session.registrations[0]
    assert app._teleport_target.service._unpack_stream is unpack_stream


def test_registered_service_speaks_for_this_daemon(
    app: DaemonApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binaries = tmp_path / "bin"
    binaries.mkdir()
    fake = binaries / "claude"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{binaries}{os.pathsep}{os.environ.get('PATH', '')}")
    app.agents.create("taken")
    session = RecordingSession()
    app._start_teleport_target(session)
    service = app._teleport_target.service

    wrong_owner = _prepare(service, "op-owner", owner="owner-other", dry_run=True)
    assert wrong_owner["error"]["code"] == "TELEPORT_OWNER_MISMATCH"

    exists = _prepare(service, "op-exists", agent="taken", dry_run=True)
    assert exists["error"]["code"] == "TELEPORT_AGENT_EXISTS"

    ok = _prepare(service, "op-ok", agent="fresh", dry_run=True)
    assert ok["ok"] is True
    reply = protocol().decode_prepare_reply(teleport().encode_frame(ok))
    assert reply.target_node == NODE
    assert "recipientPublicKey" not in ok
    assert not (app.mobe_home / "secrets/transfer/recipient-key.json").exists()
    assert list(teleport().staging_root(app.mobe_home, app.state_dir).iterdir()) == []


def test_close_closes_the_teleport_registration(app: DaemonApplication) -> None:
    session = RecordingSession()
    app._start_teleport_target(session)
    app._close()
    assert session.registrations[0].closed is True


def _direct_calls(method: Callable[..., None]) -> set[str]:
    tree = ast.parse(dedent(inspect.getsource(method)))
    (definition,) = tree.body
    assert isinstance(definition, ast.FunctionDef)
    constants = compile(tree, "<startup>", "exec").co_consts
    (code,) = (c for c in constants if isinstance(c, CodeType) and c.co_name == definition.name)
    if code.co_flags & inspect.CO_GENERATOR:
        return set()
    calls: set[str] = set()

    def collect(body: list[ast.stmt], *, allow_try: bool) -> None:
        """Follow the straight-line prefix and at most one rollback guard."""
        for statement in body:
            if isinstance(statement, ast.Try) and allow_try:
                collect(statement.body, allow_try=False)
                return
            if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
                calls.add(ast.unparse(statement.value))
            elif isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant):
                continue
            elif not isinstance(statement, (ast.Assign, ast.FunctionDef, ast.Pass)):
                return

    collect(definition.body, allow_try=True)
    return calls


def test_startup_wiring_calls_the_teleport_target_start() -> None:
    assert "self._startup_finalize_runtime(graph)" in _direct_calls(
        DaemonApplication._start_runtime
    )
    assert "self._start_teleport_target(graph.transport)" in _direct_calls(
        DaemonApplication._startup_finalize_runtime
    )


@pytest.mark.parametrize(("body", "expected"), [
    pytest.param("start(graph)", {"start(graph)"}, id="direct"),
    pytest.param("start(graph)\nyield graph", set(), id="direct-yield"),
    pytest.param("start(graph)\nreturn\nyield from ()", set(), id="direct-yield-from"),
    pytest.param("try: start(graph)\nfinally: pass\nyield graph", set(), id="rollback-yield"),
    pytest.param("try: start(graph)\nfinally: pass\nyield from ()", set(), id="rollback-yield-from"),
    pytest.param("def inner(): yield graph\nstart(graph)", {"start(graph)"}, id="nested-generator"),
    pytest.param(
        "pending = None\ndef retain():\n    hidden()\ntry:\n    start(graph)\nexcept Exception:\n    raise",
        {"start(graph)"}, id="rollback",
    ),
    pytest.param("try:\n    start(other)\nfinally:\n    cleanup()", {"start(other)"}, id="argument"),
    pytest.param("try:\n    pass\nexcept Exception:\n    start(graph)", set(), id="except"),
    pytest.param("try:\n    pass\nfinally:\n    start(graph)", set(), id="finally"),
    pytest.param("try:\n    pass\nexcept Exception:\n    raise\nelse:\n    start(graph)", set(), id="else"),
    pytest.param("try:\n    def inner():\n        start(graph)\nfinally:\n    pass", set(), id="nested"),
    pytest.param("try:\n    if False:\n        start(graph)\nfinally:\n    pass", set(), id="branch"),
    pytest.param("try:\n    return\n    start(graph)\nfinally:\n    pass", set(), id="return"),
    pytest.param("try:\n    raise RuntimeError\n    start(graph)\nfinally:\n    pass", set(), id="raise"),
    pytest.param("return\ntry:\n    start(graph)\nfinally:\n    pass", set(), id="unreachable-try"),
    pytest.param("try: result = start(graph)\nfinally: pass", set(), id="assignment"),
    pytest.param("try: return\nfinally: pass\nstart(graph)", set(), id="after-returning-try"),
    pytest.param("try:\n    try: start(graph)\n    finally: pass\nfinally: pass", set(), id="inner-try"),
])
def test_direct_calls_only_counts_unconditional_startup_statements(monkeypatch, body, expected):
    source = "def startup(graph):\n" + indent(body, "    ")
    method = DaemonApplication._start_runtime
    original = inspect.getsource
    with monkeypatch.context() as patch:
        patch.setattr(inspect, "getsource", lambda obj: source if obj is method else original(obj))
        assert _direct_calls(method) == expected
