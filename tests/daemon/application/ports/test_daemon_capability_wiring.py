"""Daemon capability grants, retired channel rows and OrgFS session checks.

The registry keeps grants separate by actor and incarnation. A member must
present its own current session to send or read organization files.
"""

from __future__ import annotations

import json
import re
from contextlib import closing
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application import (
    DaemonApplication,
    DaemonRequestError,
)
from mobe.core.app.application.messaging import orgfs_bridge
from mobe.core.app.application.messaging.orgfs_bridge import (
    _ORG_CONTEXT_READ_METHODS,
)
from mobe.core.domain.messaging.inbox import InboxService, MemoryDeliveryTransport
from mobe.core.app.daemon_wiring import daemon_dependencies as _app_injections
from mobe.kernel import canonical_agent_uri
from tests.support.members import bring_member_online
from tests.support.runtime._owned_applications import close_application, owned_applications as owned_applications

NODE = "node-1"
OWNER = "op"
ROUTE = "route:lark:ops"


class _StubPresence:
    def actor_online(self, actor: str) -> bool:
        return True

    def online_actors(self) -> tuple[str, ...]:
        return ()

    def raw_online_actors(self) -> tuple[str, ...]:
        return ()

    def liveness_keeps(self, actor: str) -> bool:
        return True

    def online_mailboxes(self) -> tuple[str, ...]:
        return ()


class _FakeSupervisor:
    def status(self) -> tuple[()]:
        return ()


class _FakeGateway:
    """A route gateway that records instead of calling the Lark API."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def send_chat(self, chat_id: str, text: str, *, idempotency_key: str) -> str:
        self.calls.append((chat_id, text))
        return "om_test"

    def send_chat_file(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"kind": "file"}

    def send_chat_image(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"kind": "image"}


def _offline_route_gateway(app: DaemonApplication) -> _FakeGateway:
    gateway = _FakeGateway()
    app._route_lark_gateway = lambda config: gateway  # type: ignore[method-assign]
    return gateway


def _application(
    request: pytest.FixtureRequest, tmp_path: Path, *, routes: bool = False
) -> DaemonApplication:
    home = tmp_path / "home"
    if routes:
        home.mkdir(parents=True, exist_ok=True)
        (home / "channels.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "gateways": [
                        {
                            "provider": "lark",
                            "name": "lark",
                            "appId": "cli_test",
                            "credentialRef": "lark-lark",
                            "routes": [
                                {"name": "ops", "type": "direct", "nativeId": "oc_ops"},
                                {
                                    "name": "alerts",
                                    "type": "direct",
                                    "nativeId": "oc_alerts",
                                },
                            ],
                            "defaultRoute": "ops",
                        }
                    ],
                }
            ),
            "utf-8",
        )
        (home / "secrets").mkdir(parents=True, exist_ok=True)
        (home / "secrets" / "lark-lark.json").write_text(
            json.dumps({"appSecret": "s"}), "utf-8"
        )
    app = DaemonApplication(
        state_dir=tmp_path,
        socket_path=tmp_path / "daemon.sock",
        node_id=NODE,
        mobe_home=home,
        owner=OWNER,
        **_app_injections(),
    )
    request.addfinalizer(lambda: close_application(app))
    app._inbox = InboxService(tmp_path / "inbox.sqlite3", MemoryDeliveryTransport())
    app._harnesses = _FakeSupervisor()  # type: ignore[assignment]
    app._presence = _StubPresence()  # type: ignore[assignment]
    return app


def _native_agent(app: DaemonApplication, name: str = "native") -> str:
    return app.handle("agent.create", {"name": name})["agent"]["uri"]


def _grant(
    app: DaemonApplication,
    *,
    actor: str,
    capability: str,
    scope: str,
    grant_id: str = "g1",
) -> None:
    """Grant with the raw ledger scope string (fixed scopes are bare words)."""

    app.handle(
        "agent.grant",
        {
            "actor": actor,
            "grantId": grant_id,
            "capability": capability,
            "scope": scope,
            "revision": 1,
        },
    )


def _targets(app: DaemonApplication, params: dict[str, Any]) -> list[str]:
    rows = app.handle("targets", params)["targets"]
    return [row["targetUri"] for row in rows]


def _array_scope(*items: str) -> str:
    return json.dumps(list(items))


def _send(
    app: DaemonApplication,
    *,
    sender: str,
    target: str,
    session: str | None,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "from": sender,
        "to": [target],
        "message": "hi",
        "summary": "hi",
    }
    if session is not None:
        params["sessionRef"] = session
    return app.handle("message.send", params)


def test_a_stored_retired_channel_grant_changes_no_answer(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    """A ``channel`` row left from before the retirement is skipped on read."""

    app = _application(request, tmp_path)
    native = bring_member_online(app, "native", "native-session", cwd="/work")
    peer = _native_agent(app, "peer")
    caller = {"actor": native, "sessionRef": "native-session"}
    space_id = _create_space(app)
    _grant(app, actor=native, capability="send-to", scope=_array_scope(peer))
    _grant(app, actor=native, capability="org-context", scope="accepted", grant_id="g2")
    _grant(app, actor=native, capability="see-actors", scope=_array_scope(peer), grant_id="g3")
    with closing(sqlite3.connect(app._agent_registry.database)) as db, db:
        db.execute(
            "INSERT INTO agent_capability_grants SELECT actor, entity_token, 'old', "
            "'channel', ?, granted_by, 1 FROM agent_capability_grants WHERE grant_id='g1'",
            (_array_scope("lark:ops"),),
        )

    capabilities = {
        grant.capability
        for grant in app._agent_session_domains.agent.read_capability_grants(native)
    }
    assert capabilities == {"send-to", "org-context", "see-actors"}
    assert app.handle("agent.grants", {"actor": peer})["grants"] == []
    assert _send(app, sender=native, target=peer, session="native-session")["ok"] is True
    assert peer in _targets(app, caller)
    read = app.handle("orgfs.read", {**caller, "spaceId": space_id, "path": "readme.md"})
    assert read["text"] == "hello"
    with pytest.raises(DaemonRequestError) as failure:
        _send(app, sender=native, target=ROUTE, session="native-session")
    assert failure.value.code == "UNSUPPORTED_TARGET"

    for grant_id in ("g1", "g2", "g3"):
        assert app.handle("agent.revoke", {"actor": native, "grantId": grant_id})["revoked"]
        remaining = app.handle("agent.grants", {"actor": native})["grants"]
        assert all(grant["grantId"] != grant_id for grant in remaining)
    assert remaining == []


def test_a_native_route_send_is_unsupported(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    app = _application(request, tmp_path, routes=True)
    native = _native_agent(app)
    gateway = _offline_route_gateway(app)

    with pytest.raises(DaemonRequestError) as failure:
        _send(app, sender=native, target=ROUTE, session=None)

    assert failure.value.code == "UNSUPPORTED_TARGET"
    assert failure.value.data == {"target": ROUTE}
    assert gateway.calls == []


def _create_space(app: DaemonApplication) -> str:
    created = app.dispatch_orgfs("orgfs.create", {"name": "team"})
    space_id = created["space_id"]
    app.dispatch_orgfs(
        "orgfs.write", {"spaceId": space_id, "path": "readme.md", "text": "hello"}
    )
    return space_id


def test_the_host_local_orgfs_read_path_is_not_fenced(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    app = _application(request, tmp_path)
    _native_agent(app)
    space_id = _create_space(app)

    read = app.handle(
        "orgfs.read", {"spaceId": space_id, "path": "readme.md"}
    )

    assert read["text"] == "hello"


def test_a_made_up_session_binding_cannot_read_the_org_folder(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    app = _application(request, tmp_path)
    native = _native_agent(app)

    with pytest.raises(DaemonRequestError) as failure:
        app.handle(
            "orgfs.read",
            {
                "actor": native,
                "sessionRef": "made-up",
                "spaceId": "space-1",
                "path": "readme.md",
            },
        )

    assert failure.value.code in ("STALE_SESSION", "SESSION_SUPERSEDED")


def test_a_foreign_owner_cannot_reuse_a_local_members_grants_and_session(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    app = _application(request, tmp_path)
    native = bring_member_online(app, "native", "native-session", cwd="/work")
    peer = _native_agent(app, "peer")
    _grant(app, actor=native, capability="send-to", scope=_array_scope(peer))
    _grant(app, actor=native, capability="org-context", scope="accepted", grant_id="g2")
    space_id = _create_space(app)
    foreign = canonical_agent_uri("other-owner", NODE, "native")
    assert app._canonical_interactive_actor(foreign) == foreign
    with pytest.raises(DaemonRequestError) as read:
        app.handle("orgfs.read", {
            "actor": foreign, "sessionRef": "native-session",
            "spaceId": space_id, "path": "readme.md",
        })
    assert read.value.code == "STALE_SESSION"
    with pytest.raises(DaemonRequestError) as send:
        _send(app, sender=foreign, target=peer, session="native-session")
    assert send.value.code == "STALE_SESSION"
    assert app._inbox.outbox_count() == 0
    assert not app._inbox.pending_messages(peer)


def test_the_org_context_read_set_covers_the_methods_it_names() -> None:
    """A renamed ``orgfs.*`` method cannot silently drop its gate."""

    source = Path(orgfs_bridge.__file__).read_text(encoding="utf-8")
    served = set(re.findall(r'method == "(orgfs\.[^"]+)"', source))
    assert served, "the source scan found no orgfs dispatch comparisons"
    assert _ORG_CONTEXT_READ_METHODS <= served
    assert {"orgfs.read", "orgfs.ls", "orgfs.stat"} <= _ORG_CONTEXT_READ_METHODS
