"""agent_entity: recovery scenarios.

Decision (S9-A, 2026-12-08): ``session.register`` is deleted.  The stale
heartbeat verdict uses a live member (``bring_member_online`` with
``live=True``).  Decision (S9 layer F, 2026-12-09): the interactive session
table is deleted, so the shared-verdict case also uses a live member and
pins ``ps`` ``interactiveSessions`` as always empty, and the unknown-carrier
switch case, which needed a row's process fence, was deleted.
"""

from __future__ import annotations

from tests.support.agent_destroy import destroy_agent
from tests.support.members import bring_member_online
from pathlib import Path
import pytest
import mobe.core.domain.cells.kinds.agent.addressing as addressing
import mobe.core.runtime.agent.home.provisioner as agent_home_module
from mobe.core.domain.cells.kinds.agent import (
    AgentRegistry,
)
from mobe.core.app.application import DaemonRequestError
from mobe.core.app.configuration.identity import normalize_agent_recipient
from mobe.core.domain.messaging.inbox import (
    InboxService,
    MemoryDeliveryTransport,
)
from mobe.core.runtime.agent.desired_state.bindings.store import ModelBindingStore
from tests.support.identity.cell_runtime import bind_adapters, registry_cell_runtime

from .support import (
    FakeInbox,
    NODE,
    OWNER,
    URI,
    _TEST_APPLICATIONS,
    _close_test_applications as _close_test_applications,
    add_bound_routine,
    address,
    application,
    enable_routine_coordinator,
    enable_routines,
    message_for,
    start_headless,
)


# --------------------------------------------------------------------------
# A6 -- destroy is real deletion
# --------------------------------------------------------------------------


def test_destroy_removes_the_record_connectors_and_pending_messages(
    tmp_path: Path,
) -> None:
    inbox = FakeInbox((message_for(URI),))
    app = application(tmp_path, inbox=inbox)
    enable_routines(app, tmp_path)
    enable_routine_coordinator(app, tmp_path)
    start_headless(app, "pi", "foo")
    assert app.agents.exists("foo")

    result = destroy_agent(app, "foo")

    assert result["destroyed"] is True
    assert result["irreversible"] is True
    assert result["stopped"] == ["pi:foo"]
    assert result["destroyedMessages"] == 1
    # The row is gone -- no tombstone, nothing to revive.  A fresh registry
    # over the same database agrees, so it is really the storage saying so.
    assert app.agents.get("foo") is None
    assert (
        AgentRegistry(
            tmp_path / "agents.sqlite3", owner=OWNER, machine=NODE
        ).get("foo")
        is None
    )
    assert app.agents.local_actors() == ()
    # The connector is gone with it, and so are its undelivered messages.
    assert app.desired_state.load().harnesses == ()
    assert app.handle("routine.list", {"actor": "user:op"})["routines"] == []
    assert inbox.pending_messages(URI) == ()
    # A destroyed agent is no longer a target.
    assert app.handle("targets", {"kind": "agent"})["targets"] == []


def test_destroy_preview_counts_member_messages_like_deletion(
    tmp_path: Path,
) -> None:
    from mobe.kernel import canonical_agent_uri, member_actor_uri

    member = canonical_agent_uri(OWNER, NODE, member_actor_uri("foo", "first"))
    inbox = InboxService(tmp_path / "inbox.sqlite3", MemoryDeliveryTransport())
    try:
        app = application(tmp_path)
        app._inbox = inbox  # type: ignore[assignment]
        app.handle("agent.create", {"name": "foo"})
        assert inbox.receive(message_for(member)).accepted

        preview = app.handle("agent.destroy.preview", {"name": "foo"})
        result = app.handle("agent.destroy", {"operationId": preview["operationId"]})

        assert preview["pendingMessages"] == 1
        assert result["destroyedMessages"] == preview["pendingMessages"]
    finally:
        inbox.close()


def test_destroy_preview_rechecks_real_routine_bindings_before_deletion(
    tmp_path: Path,
) -> None:
    app = application(tmp_path)
    enable_routines(app, tmp_path)
    enable_routine_coordinator(app, tmp_path)
    app.handle("agent.create", {"name": "foo"})
    add_bound_routine(app, "first", "foo")

    preview = app.handle("agent.destroy.preview", {"name": "foo"})

    assert preview["routines"] == ["first"]
    add_bound_routine(app, "second", "foo")

    with pytest.raises(DaemonRequestError) as failure:
        app.handle("agent.destroy", {"operationId": preview["operationId"]})

    assert failure.value.code == "PREVIEW_STALE"
    assert app.agents.get("foo") is not None
    assert {
        routine["name"]
        for routine in app.handle("routine.list", {"actor": "user:op"})["routines"]
    } == {"first", "second"}

    refreshed = app.handle("agent.destroy.preview", {"name": "foo"})
    result = app.handle("agent.destroy", {"operationId": refreshed["operationId"]})
    assert result["removedRoutines"] == ["first", "second"]
    assert app.handle("routine.list", {"actor": "user:op"})["routines"] == []


def test_destroy_preview_rejects_removed_routine_without_deleting_messages(
    tmp_path: Path,
) -> None:
    inbox = FakeInbox((message_for(URI),))
    app = application(tmp_path, inbox=inbox)
    enable_routines(app, tmp_path)
    enable_routine_coordinator(app, tmp_path)
    app.handle("agent.create", {"name": "foo"})
    add_bound_routine(app, "first", "foo")
    add_bound_routine(app, "second", "foo")

    preview = app.handle("agent.destroy.preview", {"name": "foo"})
    app.handle("routine.remove", {"name": "second", "actor": "user:op"})

    with pytest.raises(DaemonRequestError) as failure:
        app.handle("agent.destroy", {"operationId": preview["operationId"]})

    assert failure.value.code == "PREVIEW_STALE"
    assert app.agents.get("foo") is not None
    assert app.handle("routine.list", {"actor": "user:op"})["routines"][0]["name"] == "first"
    assert len(inbox.pending_messages(URI)) == 1


def test_destroy_drains_canonical_and_pre_fix_legacy_bare_messages(
    tmp_path: Path,
) -> None:
    """Verify the drain against a real InboxService, not a double.

    A fake inbox stores whatever key the test hands it, so it can only confirm
    the assumption it was built from. New sends to a registered agent always
    resolve to its four-segment URI, but an upgraded database can still hold a
    pre-fix bare recipient. Destroy must drain both without reintroducing bare
    registration or send semantics.
    """

    inbox = InboxService(tmp_path / "inbox.sqlite3", MemoryDeliveryTransport())
    try:
        app = application(tmp_path)
        app._inbox = inbox  # type: ignore[assignment]
        app.handle("agent.create", {"name": "foo"})
        official = address(app, "foo")
        assert app._resolve_agent_alias(  # type: ignore[attr-defined]
            normalize_agent_recipient(URI)
        ) == URI
        assert app._resolve_agent_alias(  # type: ignore[attr-defined]
            normalize_agent_recipient("foo")
        ) == official
        # Arrival is what fills the inbox (the zenoh endpoint calls receive);
        # a local send goes to the outbox, which is a different table.
        inbox.receive(message_for(official, "message-uri"))
        inbox.receive(message_for(URI, "message-name-uri"))
        inbox.receive(message_for("foo", "message-bare"))
        assert len(inbox.pending_messages(official)) == 1
        assert len(inbox.pending_messages(URI)) == 1
        assert len(inbox.pending_messages("foo")) == 1

        result = destroy_agent(app, "foo")

        assert result["destroyedMessages"] == 3
        assert inbox.pending_messages(official) == ()
        assert inbox.pending_messages(URI) == ()
        assert inbox.pending_messages("foo") == ()
    finally:
        inbox.close()


def test_reusing_agent_name_leaves_no_pending_member_mail_from_the_old_agent(tmp_path: Path):
    from mobe.kernel import canonical_agent_uri, member_actor_uri

    inbox = InboxService(tmp_path / "inbox.sqlite3", MemoryDeliveryTransport())
    try:
        app = application(tmp_path)
        app._inbox = inbox
        app.handle("agent.create", {"name": "foo"})
        app.agents.rename("foo", "alias")
        original_id = app.agents.require("foo").agent_id
        actor = member_actor_uri("foo", "first/now")
        member = canonical_agent_uri(OWNER, NODE, actor)
        previous = canonical_agent_uri(OWNER, NODE, member_actor_uri("foo", "former"))
        removed_aliases = (
            member, previous, "alias", canonical_agent_uri(OWNER, NODE, "alias"),
            member_actor_uri("alias", "former"), original_id,
        )
        others = (
            canonical_agent_uri(OWNER, NODE, member_actor_uri("foobar", "former")),
            canonical_agent_uri("another", NODE, actor),
            canonical_agent_uri(OWNER, "another-node", actor),
        )
        for index, target in enumerate((*removed_aliases, *others)):
            assert inbox.receive(message_for(target, f"item-{index}")).accepted
        result = destroy_agent(app, "foo")
        assert result["destroyedMessages"] == len(removed_aliases)
        app.handle("agent.create", {"name": "foo"})
        assert app.agents.require("foo").agent_id != original_id
        for target in removed_aliases:
            assert inbox.pending_messages(target) == ()
        for target in others:
            assert len(inbox.pending_messages(target)) == 1
    finally:
        inbox.close()


def test_destroy_of_an_unknown_agent_fails_loudly(tmp_path: Path) -> None:
    app = application(tmp_path)

    with pytest.raises(DaemonRequestError) as failure:
        destroy_agent(app, "nobody")

    assert failure.value.code == "AGENT_NOT_FOUND"


_DESTROY_PATHS = ("forward", "forward-switch-off", "compensating")


def _force_switch(destroy: str, monkeypatch: pytest.MonkeyPatch) -> None:
    if destroy == "forward-switch-off":
        monkeypatch.setattr(addressing, "ID_FORM_MINTING", False)


def _destroy_foo(app, destroy: str, agent) -> None:  # type: ignore[no-untyped-def]
    """Forward ``agent.destroy``, or the saga compensation that freezes nothing."""

    if destroy != "compensating":
        destroy_agent(app, "foo")
        return
    settled = app.agents.settle_destroy(
        f"agent-default-compensation:{agent.entity_token}:test",
        agent.actor,
        expected_entity_token=agent.entity_token,
    )
    assert settled.disposition == "destroyed"


@pytest.mark.parametrize("destroy", _DESTROY_PATHS)
def test_destroyed_name_rebuilds_without_inheriting_old_home_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, destroy: str
) -> None:
    """A same-name rebuild reuses the home path but none of its credentials.

    Every destroy path leaves the name free (owner decision 2026-11-19).
    """

    _force_switch(destroy, monkeypatch)
    app = application(tmp_path)
    start_headless(app, "pi", "foo")
    receipt = app._agent_session_domains._registry.home_receipt("foo")
    old = app.agents.require("foo")
    root = Path(receipt.path)
    (root / "secrets").mkdir(mode=0o700, exist_ok=True)
    sentinels = (
        root / "config" / "old-personality.json",
        root / "secrets" / "native" / "codex" / "auth.json",
        root / "secrets" / "tools" / "login.json",
        root / "state" / "old-session.json",
    )
    for sentinel in sentinels:
        sentinel.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        sentinel.write_text("NON_PRODUCTION_SENTINEL\n", encoding="utf-8")

    _destroy_foo(app, destroy, old)
    assert not root.exists()

    recreated = app.handle("agent.create", {"name": "foo"})
    assert recreated["created"] is True
    rebuilt = app.agents.require("foo")
    assert rebuilt.entity_token != old.entity_token
    assert rebuilt.agent_id != old.agent_id
    rebuilt_root = Path(
        app._agent_session_domains._registry.home_receipt("foo").path
    )
    assert rebuilt_root == root
    assert all(not sentinel.exists() for sentinel in sentinels)


@pytest.mark.parametrize("destroy", _DESTROY_PATHS)
def test_default_start_workspace_is_destroyed_and_rebuilt_with_git_skeleton(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, destroy: str
) -> None:
    """The same-name rebuild gets the old workspace path back as a bare skeleton.

    Every destroy path leaves the name free (owner decision 2026-11-19).
    """

    _force_switch(destroy, monkeypatch)
    app = application(tmp_path)
    created = app.handle(
        "agent.create",
        {"name": "foo", "harness": "codex", "runtime": "headless"},
    )
    workspace = Path(created["agent"]["cwd"])
    root = workspace.parent
    assert workspace == Path(
        app._agent_session_domains._registry.home_receipt("foo").path
    ) / "workspace"
    assert workspace.is_dir()
    assert workspace.stat().st_mode & 0o777 == 0o700
    baseline = app.handle("agent.destroy.preview", {"name": "foo"})["workspace"]
    assert baseline["path"] == str(workspace)
    assert baseline["exists"] is True
    assert baseline["files"] > 0
    assert baseline["bytes"] > 0
    assert baseline["unreadableEntries"] == 0

    (workspace / "one.txt").write_bytes(b"one\n")
    nested = workspace / "nested"
    nested.mkdir()
    (nested / "two.txt").write_bytes(b"two!!")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "must-survive.txt").write_text("outside", encoding="utf-8")
    link = workspace / "outside-link"
    link.symlink_to(outside, target_is_directory=True)
    expected_bytes = 4 + 5 + link.lstat().st_size

    preview = app.handle("agent.destroy.preview", {"name": "foo"})
    assert preview["workspace"] == {
        "path": str(workspace),
        "exists": True,
        "files": baseline["files"] + 3,
        "bytes": baseline["bytes"] + expected_bytes,
        "unreadableEntries": 0,
    }

    if destroy == "compensating":
        _destroy_foo(app, destroy, app.agents.require("foo"))
    else:
        destroyed = destroy_agent(app, "foo")
        assert destroyed["workspace"] == {
            **preview["workspace"],
            "deleted": True,
        }
    assert not root.exists()
    assert (outside / "must-survive.txt").read_text(encoding="utf-8") == "outside"

    rebuilt = app.handle(
        "agent.create",
        {"name": "foo", "harness": "codex", "runtime": "headless"},
    )
    rebuilt_workspace = Path(rebuilt["agent"]["cwd"])
    assert rebuilt_workspace == workspace
    assert rebuilt_workspace.is_dir()
    # The initialized repository is the default workspace's empty skeleton.
    assert {item.name for item in rebuilt_workspace.iterdir()} == {".git"}


def test_destroy_preview_counts_only_visible_entries_in_unreadable_subtrees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = application(tmp_path)
    created = app.handle(
        "agent.create",
        {"name": "foo", "harness": "codex", "runtime": "headless"},
    )
    workspace = Path(created["agent"]["cwd"])
    baseline = app.handle("agent.destroy.preview", {"name": "foo"})["workspace"]
    (workspace / "visible.txt").write_bytes(b"visible")
    unreadable = workspace / "unreadable"
    unreadable.mkdir()
    (unreadable / "hidden.txt").write_bytes(b"must-not-be-counted")
    scandir = agent_home_module.os.scandir

    def visible_only(path: object):  # type: ignore[no-untyped-def]
        if isinstance(path, (str, Path)) and Path(path) == unreadable:
            raise PermissionError("synthetic unreadable subtree")
        return scandir(path)  # type: ignore[arg-type]

    monkeypatch.setattr(agent_home_module.os, "scandir", visible_only)

    preview = app.handle("agent.destroy.preview", {"name": "foo"})
    assert preview["workspace"]["files"] == baseline["files"] + 1
    assert preview["workspace"]["bytes"] == baseline["bytes"] + len(b"visible")
    assert preview["workspace"]["unreadableEntries"] == 1


@pytest.mark.parametrize("destroy", _DESTROY_PATHS)
def test_repeated_destroy_resumes_cleanup_after_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, destroy: str
) -> None:
    """A resumed crashed destroy cleans the home and leaves the name as destroy left it.

    Every destroy path leaves the name free (owner decision 2026-11-19).
    """

    _force_switch(destroy, monkeypatch)
    app = application(tmp_path)
    app.handle("agent.create", {"name": "foo"})
    registry = app._agent_session_domains._registry
    original = registry.require("foo")
    receipt = registry.home_receipt("foo")
    sentinel = Path(receipt.path) / "secrets" / "old-auth.json"
    sentinel.parent.mkdir(mode=0o700, exist_ok=True)
    sentinel.write_text("NON_PRODUCTION_SENTINEL\n", encoding="utf-8")

    if destroy == "compensating":
        disposition, reservation = registry.prepare_destroy_settlement(
            "foo", original.entity_token
        )
        assert disposition is None
        assert reservation is not None
    else:
        cleanup = registry.cleanup_home

        def crash_after_revoke(_actor: str, *, expected_token: str) -> object:
            assert expected_token == receipt.resource_token
            raise RuntimeError("simulated crash after durable revoke")

        monkeypatch.setattr(registry, "cleanup_home", crash_after_revoke)
        with pytest.raises(RuntimeError, match="simulated crash"):
            registry.destroy("foo")
        monkeypatch.setattr(registry, "cleanup_home", cleanup)
    assert sentinel.exists()

    restarted = application(tmp_path)
    assert restarted.agents.get("foo") is None
    resumed = destroy_agent(restarted, "foo")
    assert resumed["cleanupResumed"] is True
    assert resumed["destroyed"] is False
    assert not Path(receipt.path).exists()

    assert restarted.handle("agent.create", {"name": "foo"})["created"] is True
    rebuilt = restarted.agents.require("foo")
    assert rebuilt.entity_token != original.entity_token
    rebuilt_registry = restarted._agent_session_domains._registry
    assert rebuilt_registry.home_receipt("foo").path == receipt.path
    assert not sentinel.exists()


# --------------------------------------------------------------------------
# A7 -- one liveness model, and it can say offline
# --------------------------------------------------------------------------


def test_a_registered_agent_that_is_not_running_reports_offline(
    tmp_path: Path,
) -> None:
    """The regression the hard-coded literal made impossible.

    `targets` used to build its rows from the list of *online* actors and then
    stamp every row "online", so no caller could ever see an offline agent.
    """

    app = application(tmp_path)
    app.handle("agent.create", {"name": "foo"})

    targets = app.handle("targets", {"kind": "agent"})["targets"]
    for row in targets:
        assert str(row.pop("agentId", "a.")).startswith("a.")

    assert targets == [
        {
            "targetKind": "agent",
            "targetUri": address(app, "foo"),
            "actor": address(app, "foo"),
            "status": "offline",
            "deliverable": True,
            "displayName": "foo",
        }
    ]


def test_an_interactive_agent_goes_offline_when_its_heartbeat_goes_stale(
    tmp_path: Path,
) -> None:
    """A live verdict, not merely "nothing is bound"."""

    app = application(tmp_path)
    clock = {"now": 0.0}
    app._clock = lambda: clock["now"]  # type: ignore[assignment]
    bring_member_online(app, "foo", "session-1", live=True)

    assert app.handle("targets", {"kind": "agent"})["targets"][0]["status"] == "online"

    clock["now"] += 1000.0

    assert app.handle("targets", {"kind": "agent"})["targets"][0]["status"] == "offline"


def test_ps_and_targets_share_one_verdict(tmp_path: Path) -> None:
    """The three models are one: ps's agents view and targets must agree."""

    app = application(tmp_path)
    clock = {"now": 0.0}
    app._clock = lambda: clock["now"]  # type: ignore[assignment]
    bring_member_online(app, "foo", "session-1", live=True)
    clock["now"] += 1000.0

    status = app.handle("ps", {})
    targets = app.handle("targets", {"kind": "agent"})["targets"]

    assert [item["actor"] for item in status["agents"]] == ["foo"]
    assert status["agents"][0]["status"] == "offline"
    assert status["interactiveSessions"] == []
    assert targets[0]["status"] == "offline"


def test_a_remote_peer_is_still_judged_by_presence(tmp_path: Path) -> None:
    """Convergence must not steal the verdict for somebody else's agent."""

    app = application(tmp_path, online=("agent:her:other-host:remote",))

    targets = app.handle("targets", {"kind": "agent"})["targets"]

    assert targets == [
        {
            "targetKind": "agent",
            "targetUri": "agent:her:other-host:remote",
            "actor": "agent:her:other-host:remote",
            "status": "online",
            "deliverable": True,
        }
    ]


def test_gc_destroy_of_a_same_name_replacement_is_refused_with_the_switch_off(
    tmp_path, monkeypatch
):
    """Name-form minting still lets a name be reused; the recheck refuses it."""
    import mobe.core.domain.cells.kinds.agent.addressing as addressing

    monkeypatch.setattr(addressing, "ID_FORM_MINTING", False)
    app = application(tmp_path)
    app.handle("agent.create", {"name": "foo"})
    selected = app.agents.require("foo")
    reserve = app._reserve_agent_destroy

    def reserve_then_replace(actor):
        token = reserve(actor)
        app.agents.destroy("foo", expected_entity_token=selected.entity_token)
        app.handle("agent.create", {"name": "foo"})
        return token

    monkeypatch.setattr(app, "_reserve_agent_destroy", reserve_then_replace)
    monkeypatch.setattr(app, "_stop_agent_runtime", lambda *_a, **_k: pytest.fail("GC stopped a changed agent"))
    result = app._destroy_agent(
        selected.uri, expected_entity_token=selected.entity_token,
        require_unpinned=True, require_offline=True,
    )
    assert result == {"ok": True, "destroyed": False, "reason": "agent-incarnation-mismatch"}
    current = app.agents.require("foo")
    assert current.uri == selected.uri == URI
    assert current.entity_token != selected.entity_token


@pytest.mark.parametrize("minting", [False, True], ids=["switch-off", "switch-on"])
def test_gc_destroy_of_a_vanished_incarnation_fails_and_releases_its_reservation(
    tmp_path, monkeypatch, minting
):
    """An incarnation destroyed between the GC scan and the reservation is
    AGENT_NOT_FOUND, as published; the reservation is still released once
    (integrator decision D15)."""
    import mobe.core.domain.cells.kinds.agent.addressing as addressing

    monkeypatch.setattr(addressing, "ID_FORM_MINTING", minting)
    app = application(tmp_path)
    app.handle("agent.create", {"name": "foo"})
    selected = app.agents.require("foo")
    reserve = app._reserve_agent_destroy
    release = app._release_agent_destroy_reservation
    released = []

    def reserve_then_destroy(actor):
        token = reserve(actor)
        app.agents.destroy("foo", expected_entity_token=selected.entity_token)
        return token

    def record_release(token):
        released.append(token)
        return release(token)

    monkeypatch.setattr(app, "_reserve_agent_destroy", reserve_then_destroy)
    monkeypatch.setattr(app, "_release_agent_destroy_reservation", record_release)
    monkeypatch.setattr(app, "_stop_agent_runtime", lambda *_a, **_k: pytest.fail("GC stopped a vanished agent"))
    with pytest.raises(Exception) as vanished:
        app._destroy_agent(
            selected.uri, expected_entity_token=selected.entity_token,
            require_unpinned=True, require_offline=True,
        )
    assert vanished.value.code == "AGENT_NOT_FOUND"
    assert len(released) == 1
    assert app.agents.get("foo") is None


def _seed_destroy_loss_state(tmp_path: Path):
    inbox = InboxService(tmp_path / "inbox.sqlite3", MemoryDeliveryTransport())
    app = application(tmp_path, inbox=inbox)
    enable_routines(app, tmp_path)
    enable_routine_coordinator(app, tmp_path)
    registry_cell_runtime(app)
    app.handle("agent.create", {"name": "foo"})
    agent = app.agents.require("foo")
    bind_adapters(app, agent, ("adapter-loss",))
    add_bound_routine(app, "first", "foo")
    add_bound_routine(app, "second", "foo")
    app._agent_liveness.bind(agent.uri, harness="pi", runtime="headless")
    store = app.desired_state.model_binding_store
    pending = store.prepare(
        agent.agent_id,
        agent.uri,
        "destroy-loss",
        0,
        {
            "authKind": "connection",
            "connectionRef": "destroy-loss",
            "configRevision": 1,
            "model": "hy4-flash",
            "harness": "pi",
            "mode": "headless",
            "intentDigest": "b" * 64,
        },
    )
    store.finalize(agent.agent_id, agent.uri, "destroy-loss", pending.request_digest, 0)
    inbox.receive(message_for(address(app, "foo"), "destroy-loss-1"))
    inbox.receive(message_for(address(app, "foo"), "destroy-loss-2"))
    return app, inbox, agent


def _destroy_loss_snapshot(app, inbox, agent):
    current = app.agents.get(agent.actor)
    binding = app._agent_liveness.binding(agent.uri)
    routes = app._routes
    launch_state = app._agent_session_domains.agent._runtime_launches
    model_status = app.desired_state.model_binding_store.status(agent.agent_id, agent.uri)
    return {
        "agent": current is not None,
        "runtime": tuple(sorted(getattr(app._harnesses, "running", {}))),
        "route": (
            None
            if routes is None
            else {
                "registered": agent.uri in routes.registered(),
                "owners": routes.owners(agent.uri),
            }
        ),
        "binding": None if binding is None else binding.to_json(),
        "adapter": () if current is None else app.agent_adapter_bindings(current),
        "routines": tuple(
            row["name"]
            for row in app.handle("routine.list", {"actor": "user:op"})["routines"]
        ),
        "messages": len(inbox.pending_messages(agent.uri)),
        "model": model_status.binding is not None,
        "reservation": launch_state.destroy_reserved(agent.actor),
    }


def _inject_destroy_loss(app, inbox, point: str, interrupt: str, tmp_path: Path, monkeypatch):
    def interrupt_destroy() -> None:
        raise RuntimeError(f"synthetic destroy loss at {point}")

    if point == "routine-second":
        coordinator = app._routine_coordinator
        assert coordinator is not None
        original_begin = coordinator.begin_remove
        calls = 0

        def begin(**kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                interrupt_destroy()
            return original_begin(**kwargs)

        monkeypatch.setattr(coordinator, "begin_remove", begin)
    elif point == "message-second":
        original_ack = inbox.ack
        calls = 0

        def ack(recipient, message_id):
            nonlocal calls
            calls += 1
            if calls == 2:
                interrupt_destroy()
            return original_ack(recipient, message_id)

        monkeypatch.setattr(inbox, "ack", ack)
    elif point == "entity-delete":
        monkeypatch.setattr(app.agents, "destroy", lambda *_args, **_kwargs: interrupt_destroy())
        monkeypatch.setattr(app.agents, "settle_destroy", lambda *_args, **_kwargs: interrupt_destroy())
    else:
        monkeypatch.setattr(ModelBindingStore, "purge_destroyed_agent", lambda *_args, **_kwargs: interrupt_destroy())


def _restart_destroy_loss_app(app, inbox, tmp_path: Path):
    actor_hosts = app._actor_hosts
    if actor_hosts is not None and not actor_hosts._closed:
        actor_hosts.drain_all(30.0)
    try:
        app._close()
    except RuntimeError as error:
        if str(error) != "actor hosts did not shut down":
            raise
        assert app._actor_hosts is not None
        host = app._actor_hosts._host
        assert host is not None
        host.drain_all(30.0)
        assert host.shutdown(30.0)
    app._close_home_lease()
    _TEST_APPLICATIONS.remove(app)
    restarted_inbox = InboxService(tmp_path / "inbox.sqlite3", MemoryDeliveryTransport())
    restarted = application(tmp_path, inbox=restarted_inbox)
    enable_routines(restarted, tmp_path)
    enable_routine_coordinator(restarted, tmp_path)
    registry_cell_runtime(restarted)
    return restarted, restarted_inbox


@pytest.mark.parametrize(
    "point",
    ["routine-second", "message-second", "entity-delete", "purge-deleted"],
)
@pytest.mark.parametrize("interrupt", ["raise", "restart"])
def test_destroy_resumes_remaining_work(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    point: str,
    interrupt: str,
) -> None:
    app, inbox, agent = _seed_destroy_loss_state(tmp_path)
    _inject_destroy_loss(app, inbox, point, interrupt, tmp_path, monkeypatch)

    with pytest.raises(RuntimeError):
        destroy_agent(app, "foo")
    pending = app.agents.find_destroy_plan(agent.agent_id)
    assert pending is not None, f"missing durable plan at {point}"
    plan, _ = pending
    assert (plan.step, bool(plan.last_error)) == ({
        "routine-second": "2", "message-second": "3", "entity-delete": "4", "purge-deleted": "5",
    }[point], True)
    assert len(plan.registration_ids) == 2
    after = _destroy_loss_snapshot(app, inbox, agent)
    assert after["agent"] is (point != "purge-deleted")
    assert after["reservation"] and after["model"]
    assert len(after["routines"]) == (1 if point == "routine-second" else 0)
    assert after["messages"] == {"routine-second": 2, "message-second": 1}.get(point, 0)
    rows = [row for row in app._agent_directory_listing({})["agents"] if row["agentId"] == agent.agent_id]
    assert len(rows) == 1
    assert rows[0]["status"] == app._agent_directory_rows()[agent.actor]["status"] == "deleting"
    assert rows[0]["cwd"] is None

    monkeypatch.undo()
    if interrupt == "restart":
        app, inbox = _restart_destroy_loss_app(app, inbox, tmp_path)
    assert app.agents.find_destroy_plan(agent.agent_id)[0] == plan
    survivors = ()
    if point != "purge-deleted":
        add_bound_routine(app, "later", "foo")
        survivors = ("later",)
    if point == "routine-second":
        add_bound_routine(app, "first", "foo")
        survivors = ("first", "later")
    preview = app.handle("agent.destroy.preview", {"name": agent.agent_id})
    resumed = app.handle("agent.destroy", {"operationId": preview["operationId"]})
    assert resumed["destroyed"] is True
    after = _destroy_loss_snapshot(app, inbox, agent)
    assert tuple(sorted(after["routines"])) == survivors
    assert not any(after[key] for key in ("agent", "messages", "model", "reservation"))
    assert app.agents.find_destroy_plan(agent.agent_id) is None
    assert app.handle("agent.create", {"name": "foo"})["created"] is True
    successor = app.agents.require("foo")
    assert successor.agent_id != agent.agent_id
    assert inbox.pending_messages(successor.uri) == ()
    assert app.routines_bound_to_agent(successor) == []


def _commit_test_destroy_plan(app, agent):
    from mobe.identity import DestroyPlan

    ids = tuple(row["registrationId"] for row in app.routines_bound_to_agent(agent))
    plan = DestroyPlan(agent.agent_id, agent.entity_token, agent.actor, ids, "1", None)
    reservation = app._reserve_agent_destroy(agent.actor).reservation_token
    try:
        app.agents.save_destroy_plan(plan, (), reservation_token=reservation)
    finally:
        app._release_agent_destroy_reservation(reservation)
    return plan


def test_restart_once_then_confirm_and_recreate(tmp_path, monkeypatch):
    app, inbox, agent = _seed_destroy_loss_state(tmp_path)
    obsolete = app.handle("agent.destroy.preview", {"name": agent.agent_id})
    _commit_test_destroy_plan(app, agent)
    with pytest.raises(DaemonRequestError) as stale:
        app.handle("agent.destroy", {"operationId": obsolete["operationId"]})
    assert stale.value.code == "PREVIEW_STALE"
    app, inbox = _restart_destroy_loss_app(app, inbox, tmp_path)
    attempts = []
    detail = "/synthetic/private/workspace/secret.fixture mode 0777"

    def fail_once(*args, **kwargs):
        plan, _ = app.agents.find_destroy_plan(agent.agent_id)
        attempts.append(plan.last_error)
        raise OSError(detail)

    with monkeypatch.context() as patch:
        patch.setattr(app, "_stop_agent_runtime", fail_once)
        app._restore_then_open_gate(lambda _callback, _phase: None)
    assert attempts == ["Automatic continuation interrupted"]
    plan, _ = app.agents.find_destroy_plan(agent.agent_id)
    assert plan.last_error == "Deletion stopped at step 1"
    app, inbox = _restart_destroy_loss_app(app, inbox, tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(app, "_stop_agent_runtime", fail_once)
        app._restore_then_open_gate(lambda _callback, _phase: None)
    assert len(attempts) == 1
    assert app.agents.find_destroy_plan(agent.agent_id)[0] == plan
    preview = app.handle("agent.destroy.preview", {"name": agent.agent_id})
    assert "step 1" in preview["summary"]
    assert all(part not in preview["summary"] for part in ("/synthetic/", "secret.fixture", "0777"))
    assert app.handle("agent.destroy", {"operationId": preview["operationId"]})["destroyed"]
    assert app.handle("agent.create", {"name": agent.actor})["created"]
    assert app.agents.require(agent.actor).agent_id != agent.agent_id
    assert not inbox.pending_all()


def test_resume_without_cell_write(tmp_path, monkeypatch):
    app, inbox, agent = _seed_destroy_loss_state(tmp_path)
    with monkeypatch.context() as patch:
        _inject_destroy_loss(app, inbox, "purge-deleted", "raise", tmp_path, patch)
        with pytest.raises(DaemonRequestError):
            destroy_agent(app, agent.actor)
    assert app.agents.get(agent.actor) is None

    class CellAuthorityUnavailable:
        def __getattr__(self, name):
            pytest.fail(f"unexpected cell operation after revocation: {name}")

    monkeypatch.setattr(app, "_cell_runtime", CellAuthorityUnavailable())
    preview = app.handle("agent.destroy.preview", {"name": agent.agent_id})
    assert app.handle("agent.destroy", {"operationId": preview["operationId"]})["destroyed"]
    assert app.agents.find_destroy_plan(agent.agent_id) is None


def test_destroy_retires_a_live_cell_member_missing_from_desired_state(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from mobe.kernel import HarnessLaunchSpec

    app = application(tmp_path)
    app.handle("agent.create", {"name": "foo"})
    agent = app.agents.require("foo")
    member = HarnessLaunchSpec("pi", agent.actor, True, member="cell-worker", session_ref="staged-ref")
    key = f"{member.harness}:{member.member}"
    status = SimpleNamespace(name=agent.actor, harness_id=key, running=False, starting=True)
    statuses = {key: status}
    actor = SimpleNamespace(
        projection=SimpleNamespace(read_launch_spec=lambda _key: member),
        read_harnesses=lambda: tuple(statuses.values()),
        read_harness=statuses.get,
        has_inflight_start=lambda name: name != agent.actor,
        left_running=lambda _name, _keys: None,
    )
    harnesses = app._harnesses
    monkeypatch.setattr(harnesses, "actor", actor, raising=False)
    monkeypatch.setattr(harnesses, "projected_worker_session_refs", lambda: {("pi", "foo", "cell-worker"): "live-ref"}, raising=False)

    def deactivate(operation):
        assert operation.target.harness.member == member.member
        assert operation.target.expected_entity_token == agent.entity_token
        assert app.agents.find_destroy_plan(agent.agent_id)[0].step == "1"
        assert app.agents.is_session_ref_retired(agent.uri, "staged-ref")
        assert app.agents.is_session_ref_retired(agent.uri, "live-ref")
        statuses.pop(key)

    monkeypatch.setattr(app, "_run_lifecycle_operation", deactivate)
    assert app.desired_state.load().harnesses == ()
    assert destroy_agent(app, agent.actor)["stopped"] == ["pi:foo"]
    assert not statuses
    assert app.agents.get(agent.actor) is None


@pytest.mark.parametrize("uncertain", [False, True])
def test_destroy_rejoins_uncertain_routine_removal(tmp_path, monkeypatch, uncertain):
    from mobe.error.routine import RoutinePortError, RoutinePortTimeout
    from mobe.kernel import PortAdmission

    app, _, agent = _seed_destroy_loss_state(tmp_path)
    plan = _commit_test_destroy_plan(app, agent)
    routine, *_ = app.routines_bound_to_agent(agent)
    coordinator = app._routine_coordinator
    operations = []
    attempts = 0
    terminal_error = RoutinePortError("synthetic", "explicitly failed")

    def begin(**kwargs):
        assert kwargs["expected_registration_id"] == routine["registrationId"]
        operations.append(kwargs["operation_id"])
        return PortAdmission.ACCEPTED

    def wait(operation_id, *, timeout):
        nonlocal attempts
        if timeout == 0.0:
            if operation_id in operations and not uncertain:
                raise terminal_error
            raise RoutinePortTimeout(operation_id)
        attempts += 1
        if attempts == 1:
            raise RoutinePortTimeout(operation_id) if uncertain else terminal_error
        return {"removed": True}

    monkeypatch.setattr(coordinator, "begin_remove", begin)
    monkeypatch.setattr(coordinator, "wait", wait)
    with pytest.raises(RoutinePortTimeout if uncertain else RoutinePortError):
        app._remove_agent_routines(agent, plan, [routine])
    assert app._remove_agent_routines(agent, plan, [routine]) == [routine["name"]]
    assert len(operations) == 2
    assert (operations[0] == operations[1]) is uncertain


def test_gc_skips_plan(tmp_path, monkeypatch):
    app, inbox, agent = _seed_destroy_loss_state(tmp_path)
    plan = _commit_test_destroy_plan(app, agent)
    before = _destroy_loss_snapshot(app, inbox, agent)
    monkeypatch.setattr(app, "_reserve_agent_destroy", lambda *_: pytest.fail("GC reserved a planned deletion"))
    assert app._destroy_agent(
        agent.uri, expected_entity_token=agent.entity_token, require_unpinned=True, require_offline=True,
    ) == {"ok": True, "destroyed": False, "reason": "agent-deleting"}
    assert app.agents.find_destroy_plan(agent.agent_id)[0] == plan
    assert _destroy_loss_snapshot(app, inbox, agent) == before


@pytest.mark.parametrize("failure", ["no-service", "no-registration", "unreadable"])
@pytest.mark.parametrize("continuing", [False, True])
def test_destroy_requires_known_routine_registrations(tmp_path, monkeypatch, failure, continuing):
    app, inbox, agent = _seed_destroy_loss_state(tmp_path)
    plan = _commit_test_destroy_plan(app, agent) if continuing else None
    def read(_agent):
        if failure == "unreadable":
            raise OSError("/synthetic/private/routines.sqlite3")
        return [{"name": "first"}]

    with monkeypatch.context() as patch:
        if failure == "no-service":
            patch.setattr(app, "_routine_service", None)
        else:
            patch.setattr(app, "routines_bound_to_agent", read)
        for check in (lambda: app._destroy_snapshot(agent), lambda: app._destroy_agent(agent.actor)):
            with pytest.raises(DaemonRequestError) as error:
                check()
            assert error.value.code == "ROUTINE_UNAVAILABLE"
            assert str(error.value) == "Cannot verify bound routines"
    saved = app.agents.find_destroy_plan(agent.agent_id)
    if plan is None:
        assert saved is None
    else:
        assert saved[0].registration_ids == plan.registration_ids
        assert saved[0].step == "2"
        assert saved[0].last_error == "Deletion stopped at step 2"
    assert app.agents.require(agent.actor).agent_id == agent.agent_id
    assert len(inbox.pending_messages(agent.uri)) == 2
