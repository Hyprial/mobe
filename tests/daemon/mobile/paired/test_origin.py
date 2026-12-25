"""Who may act as the local user: a phone whose pairing was just verified, and no other remote.

Decision (owner 2026-12-23, #2429): "a paired phone and the desktop app are you yourself".
Handlers know the local user by the origin ``ipc``.  The first half here is behaviour; the
last two tests pin the places that state that origin, so a new entry has to be reviewed.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.edge.api import invoke_member_report
from mobe.core.edge.api.ipc.router import _IpcDispatchMixin
from mobe.core.edge.api.request_catalog.agent import member
from mobe.core.edge.api.request_catalog.mobile import MobileAdmissionServer, mobile_ingress_socket_path
from tests.daemon.cells.user.test_profile import app as profile_app  # noqa: F401 - pytest fixture

from ..support import CLIENT_PUBLIC_B
from ..test_listener_e2e import _dial, _exchange, short_tmp  # noqa: F401 - pytest fixture
from .support import BOTH, Phone, PhoneApp, _hello, example
from .support import app as app

SOURCE = Path(__file__).resolve().parents[4] / "src/mobe"
LOCAL = {"_trusted_message_origin": "ipc"}
WRITE = "user.profile.set"
PARAMS = {"displayName": "Alice C.", "expectedRevision": 1}


def test_a_verified_phone_acts_as_the_local_user(app: PhoneApp) -> None:
    app.answers = {WRITE: example(WRITE, "result")}
    with Phone(app).connection() as phone:
        assert phone.call(WRITE, PARAMS)["ok"]
    assert app.calls == [(WRITE, PARAMS, LOCAL)]


def test_a_paired_phone_saves_the_profile(app: PhoneApp, profile_app: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(app, "_timed_handle", profile_app.handle)
    with Phone(app).connection() as phone:
        saved = phone.call(WRITE, PARAMS)
        assert (saved["ok"], saved["dispatch"]) == (True, "dispatched"), saved
        assert saved["result"] == {"displayName": "Alice C.", "revision": 2}
        stale = phone.call(WRITE, {**PARAMS, "displayName": "Other"})
        assert (stale["code"], stale["dispatch"]) == ("PROFILE_REVISION_CONFLICT", "dispatched")
        assert stale["data"] == saved["result"]
        assert phone.call("user.profile.get", {})["result"] == saved["result"]
    assert profile_app.handle("user.profile.get", {}, **LOCAL) == saved["result"]


@pytest.mark.parametrize("change", ["revoked", "owner", "restore", "computer", "bearer", "device", "binding"])
def test_a_connection_that_is_not_verified_again_never_acts(app: PhoneApp, change: str) -> None:
    from dataclasses import replace

    phone = Phone(app)
    with phone.connection() as live:
        frame = live.frame(WRITE, PARAMS)
        if change == "revoked":
            app.mobile_access_store().revoke(owner_uid=app.trusted_owner_uid(), client_public=phone.public)
        elif change == "owner":
            app.owner = None
        elif change == "restore":
            app.restore_done = False
        elif change == "computer":
            app.forwarding_supervisor = None
        else:
            live.session = replace(live.session, **{
                "bearer": {"bearer": "A" * 43}, "device": {"peer_public": CLIENT_PUBLIC_B},
                "binding": {"binding_id": "another"},
            }[change])
        answer = live.send(frame)[0]
        assert (answer["ok"], answer["dispatch"]) == (False, "not-dispatched"), answer
    assert app.calls == []


@pytest.fixture
def listener(app: PhoneApp, short_tmp: Path) -> Any:  # noqa: F811
    server = MobileAdmissionServer(
        app, socket_path=mobile_ingress_socket_path(short_tmp), handshake_timeout=2.0, idle_timeout=5.0)
    assert server.start() is True
    try:
        yield server
    finally:
        server.close()


def test_over_the_socket_the_session_lives_as_long_as_the_connection(app: PhoneApp, listener: Any) -> None:
    from mobe.core.edge.api.request_catalog.mobile import read_frame, write_frame

    app.answers = {WRITE: example(WRITE, "result")}
    phone, table = Phone(app), app._page_table()
    revision = {entry["name"]: entry for entry in phone.hello()[1]["methods"]}[WRITE]["revision"]
    with _dial(listener.socket_path) as conn:
        write_frame(conn, _hello(phone.host, phone.bearer, capabilities=list(BOTH)))
        assert read_frame(conn)["capabilities"] == list(BOTH)
        write_frame(conn, {
            "wire": "mobe-mobile/1", "type": "request", "requestId": "r_" + "C" * 22, "method": WRITE,
            "params": PARAMS, "revision": revision, "operationKey": "3" * 24})
        assert read_frame(conn)["ok"]
        (session,) = table._paired
        assert not session.ended.is_set()
    assert session.ended.wait(5)
    assert app.calls == [(WRITE, PARAMS, LOCAL)] and not table._paired


@pytest.mark.parametrize("known", [True, False], ids=["stolen-bearer", "no-bearer"])
def test_a_peer_of_an_organization_cannot_open_a_session(app: PhoneApp, listener: Any, known: bool) -> None:
    phone = Phone(app)
    frame = _hello(phone.host, phone.bearer if known else "A" * 43, capabilities=list(BOTH))
    reply, closed = _exchange(listener.socket_path, frame, CLIENT_PUBLIC_B)
    assert (reply["ok"], reply["code"], closed) == (False, "CALLER_NOT_AUTHORIZED", None)
    assert app.calls == [] and not app._page_table()._paired


def test_plain_forwarding_has_no_verified_device(app: PhoneApp, listener: Any) -> None:
    from mobe.core.edge.api.request_catalog.mobile import write_frame
    from mobe.kernel import connect_local_ipc

    phone = Phone(app)
    with connect_local_ipc(listener.socket_path, timeout=2.0) as conn:
        conn.settimeout(3.0)
        try:
            write_frame(conn, _hello(phone.host, phone.bearer, capabilities=list(BOTH)))
            assert conn.recv(1) == b""
        except (ConnectionResetError, BrokenPipeError):
            pass
    assert app.calls == [] and not app._page_table()._paired


def test_a_worker_and_a_member_relay_keep_their_own_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    worker = SimpleNamespace(
        epoch="e1", _worker_session_ref=lambda _actor: "s1", _fence_interactive_session=lambda actor, _params: actor,
        handle=lambda _name, _params, *, _trusted_message_origin: seen.append(_trusted_message_origin),
    )
    _IpcDispatchMixin.dispatch_worker_relay(worker, {
        "actor": "agent:alice:node:worker", "sessionRef": "s1", "daemonEpoch": "e1",
        "request": {"version": 1, "id": "1", "method": "targets", "params": {}},
    })
    monkeypatch.setattr(member, "REPORT_REGISTRY", SimpleNamespace(
        invoke=lambda *_args, trusted_message_origin: seen.append(trusted_message_origin)))
    invoke_member_report(object(), "member.report", {})
    assert seen == ["worker", "member-relay"]


def _states_local_origin(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword):
            name = node.arg or ""
        elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        else:
            continue
        if name.endswith("origin") and any(
            isinstance(item, ast.Constant) and item.value == "ipc" for item in ast.walk(node.value)
        ):
            return True
    return False


def test_only_reviewed_modules_state_the_local_origin() -> None:
    found = {
        path.relative_to(SOURCE).as_posix() for path in SOURCE.rglob("*.py")
        if _states_local_origin(ast.parse(path.read_text(encoding="utf-8")))
    }
    assert found == {
        "core/edge/api/ipc/server.py",
        "core/edge/api/ipc/page/serving.py",
        "core/app/application/onboarding/bootstrap/dispatcher.py",
        "core/app/application/onboarding/bootstrap/wire.py",
        "core/app/application/actors/agents_admin/main_agent/reset.py",
    }


def test_only_the_phone_uses_the_paired_page_entry() -> None:
    names = ("run_paired_page", "open_paired_page", "open_paired_stream", "PairedPageMixin", "_page_handle")
    found = {
        path.relative_to(SOURCE).as_posix() for path in SOURCE.rglob("*.py")
        if any(name in path.read_text(encoding="utf-8") for name in names)
    }
    assert {name for name in found if not name.startswith("core/edge/api/ipc/page/")} == {
        "core/edge/api/request_catalog/mobile/paired/__init__.py",
        "core/edge/api/request_catalog/mobile/stream/__init__.py",
    }
