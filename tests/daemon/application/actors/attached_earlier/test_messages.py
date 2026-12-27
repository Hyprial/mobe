"""#2992: an Agent registered with ``mobe agent attach`` earlier still receives messages.

A message waits in its inbox and starts nothing, next to what was already
there.  The list shows it like an Agent that was created and never started.
Under default ``MOBE_SENDER_AUTH_MODE=enforce`` (env unset), an
unauthenticated external caller claiming its URI via ``message.send`` /
``reply`` / ``ack`` / ``pending.list`` is refused with
``SENDER_NOT_AUTHENTICATED`` before and after ``begin_supervision``; under
explicit ``MOBE_SENDER_AUTH_MODE=observe``, it logs
``send.sender_unauthenticated`` without blocking.  These daemon-level tests
prove inbox admission and auth boundaries, not OS-level absence of an
untracked external shell process.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.domain.cells.interface import begin_supervision
from mobe.core.domain.messaging.inbox import InboxService
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.acceptance.acceptance_support import boot_like_services, send, send_params
from tests.daemon.delivery.message.test_authenticated_message_sender import (
    NODE,
    OWNER,
    _Harnesses,
    _LoopbackTransport,
    _Presence,
    _close_app,
)
from tests.support.golden.app import OWNER_TARGET, golden_daemon as golden_daemon


def _waiting(app: Any, actor: str) -> list[str]:
    listed = app.handle("message.query", {"actor": actor, "view": "inbox"})
    return [str(item["message"]) for item in listed["entries"]]


def _shown(app: Any, name: str) -> dict[str, Any]:
    [row] = [item for item in app.handle("agent.list", {})["agents"] if item["actor"] == name]
    return {key: row[key] for key in ("status", "runtime", "sessionId")}


@contextmanager
def _env_auth_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, mode: str | None
) -> Iterator[DaemonApplication]:
    if mode is None:
        monkeypatch.delenv("MOBE_SENDER_AUTH_MODE", raising=False)
    else:
        monkeypatch.setenv("MOBE_SENDER_AUTH_MODE", mode)
    state = tmp_path / "state"
    app = DaemonApplication(
        state_dir=state,
        socket_path=state / "daemon.sock",
        node_id=NODE,
        owner=OWNER,
        **daemon_dependencies(),
    )
    transport = _LoopbackTransport()
    inbox = InboxService(tmp_path / "inbox.sqlite3", transport)
    transport.service = inbox
    app._inbox = inbox
    app._presence = _Presence()  # type: ignore[assignment]
    app._harnesses = _Harnesses()  # type: ignore[assignment]
    try:
        yield app
    finally:
        _close_app(app)


@pytest.mark.parametrize("attached", [True, False], ids=["attached", "detached"])
def test_a_message_waits_and_starts_nothing(golden_daemon, monkeypatch, attached: bool) -> None:
    daemon, _recorder = boot_like_services(
        golden_daemon(bypass=False, links=False, bound_owner=True), monkeypatch
    )
    app = daemon.app
    app.agents.create("plain")
    agent = app.agents.create("ext", capabilities={"custody": "external", "attached": attached})
    assert send(app, OWNER_TARGET, agent.uri, "first")["deliveries"][0]["accepted"] is True

    app._restore_persona_routes()
    app._seed_agent_bindings()
    app._wake_pending_dormant_agents()
    assert send(app, OWNER_TARGET, agent.uri, "second")["deliveries"][0]["accepted"] is True

    assert _waiting(app, agent.uri) == ["body first ☃", "body second ☃"]
    assert all(row.name != "ext" for row in app.desired_state.load().harnesses)
    assert _shown(app, "ext") == _shown(app, "plain")
    assert _shown(app, "ext")["status"] == "offline"


@pytest.mark.parametrize("attached", [True, False], ids=["attached", "detached"])
def test_enforce_refuses_unauthenticated_external_caller_before_and_after_first_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, attached: bool
) -> None:
    with _env_auth_app(tmp_path, monkeypatch, mode=None) as app:
        assert app._sender_auth_enforced is True
        plain = app.agents.create("plain")
        agent = app.agents.create("ext", capabilities={"custody": "external", "attached": attached})
        seeded = send(app, f"user:{OWNER}", agent.uri, "seed")
        seeded_id = str(seeded["messageId"])

        calls: list[tuple[str, dict[str, Any]]] = [
            ("message.send", {**send_params(agent.uri, "blocked"), "to": [plain.uri]}),
            ("message.reply", {"from": agent.uri, "messageId": seeded_id, "message": "forged"}),
            ("message.ack", {"from": agent.uri, "messageId": seeded_id}),
            ("message.pending.list", {"from": agent.uri}),
        ]
        for phase in ("before-start", "after-start"):
            if phase == "after-start":
                assert begin_supervision(app.agents, app.agents.get("ext")) is True
            records: list[tuple[str, dict[str, Any]]] = []
            monkeypatch.setattr(
                app, "_log", lambda _level, _component, event, **fields: records.append((event, fields))
            )
            for method, params in calls:
                with pytest.raises(DaemonRequestError) as refused:
                    app.handle(method, params, _trusted_message_origin="ipc")
                assert refused.value.code == ipc_errors.SENDER_NOT_AUTHENTICATED
            assert sum(
                1
                for event, fields in records
                if event == "send.sender_unauthenticated" and fields.get("claimedActor") == agent.uri
            ) == len(calls)
            assert _waiting(app, plain.uri) == []
            assert _waiting(app, agent.uri) == ["body seed ☃"]


def test_observe_mode_warns_without_blocking_unauthenticated_external_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _env_auth_app(tmp_path, monkeypatch, mode="observe") as app:
        assert app._sender_auth_enforced is False
        plain = app.agents.create("plain")
        agent = app.agents.create("ext", capabilities={"custody": "external", "attached": True})
        records: list[tuple[str, dict[str, Any]]] = []
        monkeypatch.setattr(
            app, "_log", lambda _level, _component, event, **fields: records.append((event, fields))
        )

        sent = app.handle(
            "message.send",
            {**send_params(agent.uri, "observed"), "to": [plain.uri]},
            _trusted_message_origin="ipc",
        )
        assert sent["deliveries"][0]["accepted"] is True
        assert _waiting(app, plain.uri) == ["body observed ☃"]
        assert any(
            event == "send.sender_unauthenticated"
            and fields.get("method") == "message.send"
            and fields.get("claimedActor") == agent.uri
            for event, fields in records
        )
