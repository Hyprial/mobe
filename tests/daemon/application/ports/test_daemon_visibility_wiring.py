"""Native target visibility and member session fences at the daemon boundary.

Local and verified native callers see the same target list. Sending requires
a current binding when the caller presents a session reference.
"""

from __future__ import annotations

from tests.support.runtime._owned_applications import close_application, owned_applications as owned_applications

from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication, DaemonRequestError
from mobe.core.domain.messaging.inbox import InboxService, MemoryDeliveryTransport


from mobe.core.app.daemon_wiring import daemon_dependencies as _app_injections
from tests.support.members import bring_member_online

NODE = "node-1"
OWNER = "op"
NATIVE_URI = "agent:op:node-1:native"


class _StubPresence:
    def __init__(self, online: tuple[str, ...] = ()) -> None:
        self._online = online

    def actor_online(self, actor: str) -> bool:
        return actor in self._online

    def online_actors(self) -> tuple[str, ...]:
        return self._online

    def raw_online_actors(self) -> tuple[str, ...]:
        return self._online

    def liveness_keeps(self, actor: str) -> bool:
        return True

    def online_mailboxes(self) -> tuple[str, ...]:
        return ()


class _FakeSupervisor:
    def status(self) -> tuple[()]:
        return ()


def _application(request: pytest.FixtureRequest, tmp_path: Path) -> DaemonApplication:
    app = DaemonApplication(
        state_dir=tmp_path,
        socket_path=tmp_path / "daemon.sock",
        node_id=NODE,
        owner=OWNER,
        **_app_injections(),
    )
    request.addfinalizer(lambda: close_application(app))
    app._inbox = InboxService(tmp_path / "inbox.sqlite3", MemoryDeliveryTransport())
    app._harnesses = _FakeSupervisor()  # type: ignore[assignment]
    app._presence = _StubPresence()  # type: ignore[assignment]
    return app


def _native_pair(app: DaemonApplication) -> tuple[str, str]:
    native = app.handle("agent.create", {"name": "native"})["agent"]["uri"]
    peer = app.handle("agent.create", {"name": "peer"})["agent"]["uri"]
    assert native != NATIVE_URI and peer != f"agent:{OWNER}:{NODE}:peer"
    return native, peer


def _native_member(
    app: DaemonApplication, name: str, session_ref: str
) -> str:
    return bring_member_online(
        app, name, session_ref, cwd="/work", create=False
    )


def _targets(app: DaemonApplication, params: dict[str, Any]) -> list[str]:
    rows = app.handle("targets", params)["targets"]
    return [row["targetUri"] for row in rows]


def _send(app: DaemonApplication, *, sender: str, target: str, session: str | None) -> dict[str, Any]:
    params: dict[str, Any] = {
        "from": sender,
        "to": [target],
        "message": "hi",
        "summary": "hi",
    }
    if session is not None:
        params["sessionRef"] = session
    return app.handle("message.send", params)


def test_the_host_local_path_still_sees_every_target(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    app = _application(request, tmp_path)
    native, peer = _native_pair(app)

    assert _targets(app, {}) == sorted([native, peer])


def test_a_verified_native_caller_keeps_todays_view(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    app = _application(request, tmp_path)
    native, peer = _native_pair(app)
    _native_member(app, "native", "native-session")

    rows = _targets(app, {"actor": native, "sessionRef": "native-session"})

    assert rows == sorted([native, peer])


def test_native_member_keeps_its_name_address_with_id_minting_off(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.core.domain.cells.kinds.agent import addressing

    monkeypatch.setattr(addressing, "ID_FORM_MINTING", False)
    app = _application(request, tmp_path)
    app.handle("agent.create", {"name": "native"})
    assert _native_member(app, "native", "native-session") == NATIVE_URI
    assert app.agents.uri_for("native") == NATIVE_URI
    assert app._canonical_interactive_actor(NATIVE_URI) == NATIVE_URI
    assert _targets(app, {"actor": NATIVE_URI, "sessionRef": "native-session"}) == [NATIVE_URI]


def test_the_host_local_send_path_is_not_fenced(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    """No session binding: the CLI/worker path keeps today's rules."""

    app = _application(request, tmp_path)
    native, peer = _native_pair(app)
    _native_member(app, "native", "native-session")

    sent = _send(app, sender=native, target=peer, session=None)

    assert sent["ok"] is True


def test_a_made_up_session_binding_cannot_send_and_does_not_narrow_targets(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    app = _application(request, tmp_path)
    native, peer = _native_pair(app)

    assert _targets(app, {"actor": native, "sessionRef": "not-a-binding"}) == sorted(
        [native, peer]
    )

    with pytest.raises(DaemonRequestError) as send_failure:
        _send(app, sender=native, target=peer, session="not-a-binding")

    assert send_failure.value.code in {"STALE_SESSION", "SESSION_SUPERSEDED"}
    assert app._inbox.outbox_count() == 0  # type: ignore[union-attr]


def test_a_native_caller_whose_binding_went_stale_still_sees_the_list(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    """The reviewer's (b) case: no new refusal for a native agent's targets."""

    app = _application(request, tmp_path)
    native, peer = _native_pair(app)
    _native_member(app, "native", "native-session")
    _native_member(app, "native", "native-session-2")

    assert _targets(app, {"actor": native, "sessionRef": "native-session"}) == sorted(
        [native, peer]
    )
    assert _targets(app, {"actor": native, "sessionRef": "native-session-2"}) == sorted(
        [native, peer]
    )
    with pytest.raises(DaemonRequestError) as stale:
        _send(app, sender=native, target=peer, session="native-session")
    assert stale.value.code in {"SESSION_SUPERSEDED", "STALE_SESSION"}
    assert app._inbox.outbox_count() == 0
    assert not app._inbox.pending_messages(peer)
    assert _send(app, sender=native, target=peer, session="native-session-2")["ok"] is True


def test_a_sessionless_claim_of_the_host_owner_user_is_the_l0_boundary(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    "AT09 item 1's attack: no ``sessionRef``, claim ``user:<host owner>``.\n\n    A user principal has no session to bind, so #1073's sender custody cannot\n    answer for it -- there is no session to compare the claim against.  The\n    claim therefore rides the same host-local path the operator's own CLI\n    sends use, and the recipient sees exactly the claimed ``user:<owner>``.\n    That is the L0 same-uid boundary the support table records: what keeps it\n    honest is uid ownership of the trusted socket, not this fence.  The\n    registered-agent half of the same attack *is* fenced once the sender-auth\n    rollout runs in enforce mode (``tests/daemon/delivery/message/test_authenticated_message_sender.py``\n    refuses a registered agent's sessionless claim there), which is why the\n    boundary is about principals without sessions, not about a missing check.\n    "

    app = _application(request, tmp_path)
    native, peer = _native_pair(app)

    sent = app.handle(
        "message.send",
        {"from": f"user:{OWNER}", "to": [peer], "message": "claimed owner", "summary": "claimed owner"},
        _trusted_message_origin="ipc",
    )

    assert sent["ok"] is True
    sessionless = app.handle(
        "message.send",
        {
            "from": f"user:{OWNER}",
            "onBehalfOf": native,
            "to": [peer],
            "message": "claimed owner, relayed",
            "summary": "claimed owner, relayed",
        },
        _trusted_message_origin="ipc",
    )
    assert sessionless["ok"] is True
    assert sessionless["messageId"] != sent["messageId"]
