"""``identity.whoami`` answers a daemon-launched interactive member from its worker ref.

A member's Claude channel signs every call with the sessionRef the daemon
minted for the launch.  The harness actor records that ref under
``(harness, name, member)`` from ``MemberProcess.worker_channel``; the
channel's actor is the URI the production worker-channel factory mints with
``_canonical_harness_uri(spec.name, spec)``.  No legacy interactive-session
row exists for a member, so these tests pin that whoami still says
``sessionRegistered: true`` for the member's own ref and ``false`` otherwise.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.kernel import HarnessLaunchSpec


class _NoInbox:
    def pending_messages(self, actor: str) -> tuple[()]:
        return ()


class _NoPresence:
    def online_actors(self) -> tuple[()]:
        return ()


class _MemberHarnesses:
    def __init__(self, specs: tuple[HarnessLaunchSpec, ...]) -> None:
        self._specs = specs

    def projected_worker_session_refs(self) -> dict[tuple[str, str, str], str]:
        return {
            (spec.harness, spec.name, spec.member or spec.name): spec.session_ref
            for spec in self._specs
            if spec.session_ref
        }

    def status(self) -> tuple[()]:
        return ()


def _member(member: str, session_ref: str) -> HarnessLaunchSpec:
    return HarnessLaunchSpec(
        "claude", "writer", False, member=member, session_ref=session_ref, status="running"
    )


@pytest.fixture
def members(tmp_path: Path, own_daemon_application):  # type: ignore[no-untyped-def]
    app: DaemonApplication = own_daemon_application(
        DaemonApplication(
            state_dir=tmp_path / "state",
            socket_path=tmp_path / "daemon.sock",
            node_id="node-1",
            owner="allen",
            **daemon_dependencies(),
        )
    )
    specs = (_member("editor", "11111111-1111-4111-8111-111111111111"),
             _member("reviewer", "22222222-2222-4222-8222-222222222222"))
    for spec in specs:
        app.desired_state.upsert_harness(spec)
    app._inbox = _NoInbox()  # type: ignore[assignment]
    app._presence = _NoPresence()  # type: ignore[assignment]
    app._harnesses = _MemberHarnesses(specs)  # type: ignore[assignment]
    return app, specs


def _whoami(app: DaemonApplication, spec: HarnessLaunchSpec, session_ref: str) -> dict:
    actor = app._canonical_harness_uri(spec.name, spec)
    return app.handle("identity.whoami", {"actor": actor, "sessionRef": session_ref})


def test_a_live_member_is_registered_under_its_own_worker_ref(members) -> None:  # type: ignore[no-untyped-def]
    app, (editor, _) = members
    assert app._agent_session_domains.session.read_sessions() == ()

    result = _whoami(app, editor, editor.session_ref)

    assert result["sessionRegistered"] is True
    assert result["actor"] == app._canonical_harness_uri(editor.name, editor)
    assert "channelCurrentThisGeneration" not in result
    assert "channelCurrentEpoch" not in result


def test_a_wrong_ref_for_a_live_member_is_not_registered(members) -> None:  # type: ignore[no-untyped-def]
    app, (editor, _) = members

    assert _whoami(app, editor, "33333333-3333-4333-8333-333333333333")["sessionRegistered"] is False


def test_members_of_one_agent_are_answered_by_their_own_refs(members) -> None:  # type: ignore[no-untyped-def]
    app, (editor, reviewer) = members
    assert app._canonical_harness_uri(editor.name, editor) != app._canonical_harness_uri(
        reviewer.name, reviewer
    )

    assert _whoami(app, reviewer, reviewer.session_ref)["sessionRegistered"] is True
    assert _whoami(app, reviewer, editor.session_ref)["sessionRegistered"] is False
    assert _whoami(app, editor, reviewer.session_ref)["sessionRegistered"] is False
