# Tests for main Agent claim recovery after an interrupted home-create (#1875):
# - Interrupts the real home-create path after prepare_create_record stores
#   agent-home-effect:create:mobe (without replacing agents.create).
# - Case 1: retry (in-process and across a daemon restart, including when the
#   home directory is already provisioned before commit_create_record fails,
#   and when a clock-advanced retry crashes before marking) must converge on
#   mobe as the sole main Agent with no stray mobe-2.
# - Case 2: a user's public agent.create for mobe after the same interruption
#   (in-process and across a daemon restart) must never be adopted as main;
#   the main Agent takes the next free name (mobe-2).
# - Edge cases: invalidation ordering under a failed/interrupted user create,
#   rejected public creates leaving a valid claim intact, and concurrent
#   ensure vs public create serialization.
"""Interrupted home-create recovery and public-create isolation for main Agent."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.actors.agents_admin.main_agent import CLAIM_FILE
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.runtime.agent.home.config import AgentConfig
from mobe.core.runtime.agent.home.provisioner import AgentHomeError, HomeReceipt
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.acceptance.acceptance_support import boot_like_services
from tests.daemon.onboarding.wire.wire_support import commit_test_account
from tests.support.golden.app import OWNER, OWNER_UID, golden_daemon as golden_daemon


@pytest.fixture
def app(golden_daemon, monkeypatch):
    daemon, _ = boot_like_services(
        golden_daemon(bound_owner=True, id_form=True), monkeypatch
    )
    return daemon.app


def call(app, method, params):
    return app.handle(method, params, _trusted_message_origin="ipc")


def public_create(app, params):
    return METHOD_REGISTRY.invoke(
        app, "agent.create", params, trusted_message_origin="ipc"
    )


def rows(app):
    return {row["actor"]: row for row in call(app, "agent.list", {})["agents"]}


def pending_create_payload(app, actor: str) -> dict | None:
    row = app._agent_registry._db.execute(
        "SELECT payload FROM lifecycle_resources WHERE resource_key = ?",
        (f"agent-home-effect:create:{actor}",),
    ).fetchone()
    return None if row is None else json.loads(str(row["payload"]))


def open_bound_app(home: Path, state: Path) -> DaemonApplication:
    return DaemonApplication(
        state_dir=state,
        socket_path=state / "daemon.sock",
        node_id="node-1",
        owner=None,
        user_id=None,
        mobe_home=home,
        **daemon_dependencies(),
    )


def prepare_bound_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path]:
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    monkeypatch.delenv("MOBE_USER_ID", raising=False)
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
    home = tmp_path / "home"
    state = home / "state"
    state.mkdir(parents=True, mode=0o700)
    commit_test_account(
        home, owner=OWNER, issuer="https://issuer.example.test", user_id=OWNER_UID
    )
    return home, state


def test_case1_interrupted_home_create_retry_marks_mobe_only(app, monkeypatch):
    before_actors = set(rows(app))
    claim = app.state_dir / CLAIM_FILE
    provisioner = app._agent_registry.home_provisioner
    original_provision = provisioner.provision_claimed
    monkeypatch.setattr(
        provisioner,
        "provision_claimed",
        lambda receipt: (_ for _ in ()).throw(
            RuntimeError("interrupted after reservation")
        ),
    )

    app._startup_ensure_main_agent()

    assert app._main_agent_retry is True
    assert app.agents.current("mobe") is None
    assert claim.exists()
    claim_data = json.loads(claim.read_text(encoding="utf-8"))
    stored = pending_create_payload(app, "mobe")
    assert stored is not None
    assert stored["agent"]["entityToken"] == claim_data["entityToken"]

    monkeypatch.setattr(provisioner, "provision_claimed", original_provision)
    listed = rows(app)

    assert set(listed) == before_actors | {"mobe"}
    assert listed["mobe"]["main"] is True
    assert app.agents.require("mobe").entity_token == claim_data["entityToken"]
    assert app._main_agent_retry is False
    assert not claim.exists()


def test_case1_interrupted_home_create_survives_daemon_restart(tmp_path, monkeypatch):
    home, state = prepare_bound_home(tmp_path, monkeypatch)
    claim = state / CLAIM_FILE

    first = open_bound_app(home, state)
    try:
        monkeypatch.setattr(
            first._agent_registry,
            "commit_create_record",
            lambda reservation, receipt: (_ for _ in ()).throw(
                sqlite3.OperationalError("crash before row commit")
            ),
        )
        first._startup_ensure_main_agent()
        assert first._main_agent_retry is True
        assert first.agents.current("mobe") is None
        assert claim.exists()
        claim_data = json.loads(claim.read_text(encoding="utf-8"))
        stored = pending_create_payload(first, "mobe")
        assert stored is not None
        assert stored["agent"]["entityToken"] == claim_data["entityToken"]
        assert (home / "agents" / "mobe" / "state" / "home-receipt.json").exists()
    finally:
        first._close()
        first._close_home_lease()

    restarted = open_bound_app(home, state)
    try:
        restarted._startup_ensure_main_agent()
        agents = list(restarted.agents.list())
        assert [agent.actor for agent in agents] == ["mobe"]
        assert agents[0].is_main is True
        assert agents[0].entity_token == claim_data["entityToken"]
        assert restarted._main_agent_retry is False
        assert not claim.exists()
    finally:
        restarted._close()
        restarted._close_home_lease()


def test_case1_retry_preserves_claim_timestamp_if_second_crash_happens_before_mark(
    tmp_path, monkeypatch
):
    home, state = prepare_bound_home(tmp_path, monkeypatch)
    claim = state / CLAIM_FILE

    first = open_bound_app(home, state)
    try:
        monkeypatch.setattr(
            first._agent_registry.home_provisioner,
            "provision_claimed",
            lambda receipt: (_ for _ in ()).throw(
                RuntimeError("interrupted after reservation")
            ),
        )
        first._startup_ensure_main_agent()
        claim_data = json.loads(claim.read_text(encoding="utf-8"))
    finally:
        first._close()
        first._close_home_lease()

    second = open_bound_app(home, state)
    try:
        later_ms = claim_data["atMs"] + 60_000
        monkeypatch.setattr(second._agent_registry, "_clock", lambda: later_ms)
        monkeypatch.setattr(
            second,
            "_mark_main_agent",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                RuntimeError("crash before mark")
            ),
        )
        with pytest.raises(RuntimeError, match="crash before mark"):
            second._ensure_main_agent()
        assert second.agents.require("mobe").entity_token == claim_data["entityToken"]
        assert second.agents.require("mobe").is_main is False
        assert json.loads(claim.read_text(encoding="utf-8"))["atMs"] == claim_data["atMs"]
    finally:
        second._close()
        second._close_home_lease()

    third = open_bound_app(home, state)
    try:
        third._startup_ensure_main_agent()
        agents = list(third.agents.list())
        assert [agent.actor for agent in agents] == ["mobe"]
        assert agents[0].is_main is True
        assert agents[0].entity_token == claim_data["entityToken"]
        assert not claim.exists()
    finally:
        third._close()
        third._close_home_lease()


def test_case2_user_create_after_interrupted_home_create_is_never_marked_main(
    app, monkeypatch
):
    claim = app.state_dir / CLAIM_FILE
    provisioner = app._agent_registry.home_provisioner
    original_provision = provisioner.provision_claimed
    monkeypatch.setattr(
        provisioner,
        "provision_claimed",
        lambda receipt: (_ for _ in ()).throw(
            RuntimeError("interrupted after reservation")
        ),
    )

    app._startup_ensure_main_agent()

    assert app._main_agent_retry is True
    assert app.agents.current("mobe") is None
    assert claim.exists()
    claim_data = json.loads(claim.read_text(encoding="utf-8"))
    stored = pending_create_payload(app, "mobe")
    assert stored is not None
    assert stored["agent"]["entityToken"] == claim_data["entityToken"]

    monkeypatch.setattr(provisioner, "provision_claimed", original_provision)
    call(app, "agent.create", {"name": "mobe"})

    listed = rows(app)
    assert listed["mobe"]["main"] is False
    assert listed["mobe-2"]["main"] is True
    assert app._main_agent_retry is False
    assert not claim.exists()


def test_case2_user_create_after_interrupted_home_create_across_restart(
    tmp_path, monkeypatch
):
    home, state = prepare_bound_home(tmp_path, monkeypatch)
    claim = state / CLAIM_FILE

    first = open_bound_app(home, state)
    try:
        provisioner = first._agent_registry.home_provisioner
        monkeypatch.setattr(
            provisioner,
            "provision_claimed",
            lambda receipt: (_ for _ in ()).throw(
                RuntimeError("interrupted after reservation")
            ),
        )
        first._startup_ensure_main_agent()
        assert first._main_agent_retry is True
        assert first.agents.current("mobe") is None
        assert claim.exists()
        claim_data = json.loads(claim.read_text(encoding="utf-8"))
        stored = pending_create_payload(first, "mobe")
        assert stored is not None
        assert stored["agent"]["entityToken"] == claim_data["entityToken"]
    finally:
        first._close()
        first._close_home_lease()

    restarted = open_bound_app(home, state)
    try:
        public_create(restarted, {"name": "mobe"})
        assert not claim.exists()
    finally:
        restarted._close()
        restarted._close_home_lease()

    after_user_create = open_bound_app(home, state)
    try:
        after_user_create._startup_ensure_main_agent()
        assert after_user_create.agents.require("mobe").is_main is False
        assert after_user_create.agents.require("mobe-2").is_main is True
        assert after_user_create._main_agent_retry is False
        assert not claim.exists()
    finally:
        after_user_create._close()
        after_user_create._close_home_lease()


def test_case2_public_create_invalidates_claim_before_create_commit(
    app, monkeypatch
):
    claim = app.state_dir / CLAIM_FILE
    provisioner = app._agent_registry.home_provisioner
    original_provision = provisioner.provision_claimed
    monkeypatch.setattr(
        provisioner,
        "provision_claimed",
        lambda receipt: (_ for _ in ()).throw(
            RuntimeError("interrupted after reservation")
        ),
    )
    app._startup_ensure_main_agent()
    assert claim.exists()

    claim_exists_during_provision: list[bool] = []

    def observe_and_provision(receipt):
        claim_exists_during_provision.append(claim.exists())
        return original_provision(receipt)

    monkeypatch.setattr(provisioner, "provision_claimed", observe_and_provision)
    call(app, "agent.create", {"name": "mobe"})

    assert claim_exists_during_provision == [False]
    listed = rows(app)
    assert listed["mobe"]["main"] is False
    assert listed["mobe-2"]["main"] is True


def test_failed_user_create_after_invalidation_leaves_no_stray_unmarked_mobe(
    tmp_path, monkeypatch
):
    home, state = prepare_bound_home(tmp_path, monkeypatch)
    claim = state / CLAIM_FILE

    first = open_bound_app(home, state)
    try:
        monkeypatch.setattr(
            first._agent_registry.home_provisioner,
            "provision_claimed",
            lambda receipt: (_ for _ in ()).throw(
                RuntimeError("interrupted after reservation")
            ),
        )
        first._startup_ensure_main_agent()
        assert claim.exists()
        with pytest.raises(DaemonRequestError):
            public_create(first, {"name": "mobe"})
        assert not claim.exists()
        assert first.agents.current("mobe") is None
        assert pending_create_payload(first, "mobe") is not None
    finally:
        first._close()
        first._close_home_lease()

    restarted = open_bound_app(home, state)
    try:
        restarted._startup_ensure_main_agent()
        agents = list(restarted.agents.list())
        assert [agent.actor for agent in agents] == ["mobe-2"]
        assert agents[0].is_main is True
        assert not claim.exists()
    finally:
        restarted._close()
        restarted._close_home_lease()


def test_settled_failed_user_create_aborts_reservation_and_ensure_gets_mobe(
    app, monkeypatch
):
    before_actors = set(rows(app))
    claim = app.state_dir / CLAIM_FILE
    provisioner = app._agent_registry.home_provisioner
    original_provision = provisioner.provision_claimed
    monkeypatch.setattr(
        provisioner,
        "provision_claimed",
        lambda receipt: (_ for _ in ()).throw(
            RuntimeError("interrupted after reservation")
        ),
    )
    app._startup_ensure_main_agent()
    assert claim.exists()

    monkeypatch.setattr(
        provisioner,
        "provision_claimed",
        lambda receipt: (_ for _ in ()).throw(
            AgentHomeError("unowned-residue", receipt.actor, "reserve")
        ),
    )
    with pytest.raises(DaemonRequestError):
        call(app, "agent.create", {"name": "mobe"})
    assert not claim.exists()
    assert pending_create_payload(app, "mobe") is None

    monkeypatch.setattr(provisioner, "provision_claimed", original_provision)
    listed = rows(app)
    assert set(listed) == before_actors | {"mobe"}
    assert listed["mobe"]["main"] is True


def test_rejected_public_create_preserves_claim_for_recovery(tmp_path, monkeypatch):
    home, state = prepare_bound_home(tmp_path, monkeypatch)
    claim = state / CLAIM_FILE

    first = open_bound_app(home, state)
    try:
        monkeypatch.setattr(
            first,
            "_mark_main_agent",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                RuntimeError("crash before mark")
            ),
        )
        with pytest.raises(RuntimeError, match="crash before mark"):
            first._ensure_main_agent()
        assert first.agents.require("mobe").is_main is False
        assert claim.exists()

        with pytest.raises(DaemonRequestError) as exists_error:
            public_create(first, {"name": "mobe"})
        assert exists_error.value.code == ipc_errors.AGENT_EXISTS
        assert claim.exists()
    finally:
        first._close()
        first._close_home_lease()

    restarted = open_bound_app(home, state)
    try:
        restarted._startup_ensure_main_agent()
        agents = list(restarted.agents.list())
        assert [agent.actor for agent in agents] == ["mobe"]
        assert agents[0].is_main is True
        assert not claim.exists()
    finally:
        restarted._close()
        restarted._close_home_lease()


def test_concurrent_public_create_and_ensure_never_marks_user_agent(
    tmp_path, monkeypatch
):
    home, state = prepare_bound_home(tmp_path, monkeypatch)
    app = open_bound_app(home, state)
    try:
        provisioner = app._agent_registry.home_provisioner
        original_provision = provisioner.provision_claimed
        original_lock = app._main_agent_lock
        entered = threading.Event()
        user_waiting = threading.Event()
        release = threading.Event()
        first_call = True
        ensure_tid: list[int] = []

        def pause_first_provision(receipt):
            nonlocal first_call
            if first_call:
                first_call = False
                entered.set()
                assert release.wait(5.0)
            return original_provision(receipt)

        def track_lock():
            if ensure_tid and threading.get_ident() != ensure_tid[0]:
                user_waiting.set()
            return original_lock()

        monkeypatch.setattr(provisioner, "provision_claimed", pause_first_provision)
        monkeypatch.setattr(app, "_main_agent_lock", track_lock)

        ensure_result: list[object] = []
        user_result: list[object] = []

        def run_ensure():
            ensure_tid.append(threading.get_ident())
            try:
                ensure_result.append(app._ensure_main_agent())
            except BaseException as error:  # noqa: BLE001
                ensure_result.append(error)

        def run_user():
            assert entered.wait(5.0)
            try:
                user_result.append(public_create(app, {"name": "mobe"}))
            except BaseException as error:  # noqa: BLE001
                user_result.append(error)

        ensure_thread = threading.Thread(target=run_ensure)
        user_thread = threading.Thread(target=run_user)
        ensure_thread.start()
        user_thread.start()
        assert entered.wait(5.0)
        assert user_waiting.wait(5.0)
        release.set()
        ensure_thread.join(timeout=10.0)
        user_thread.join(timeout=10.0)
        assert not ensure_thread.is_alive()
        assert not user_thread.is_alive()

        assert len(ensure_result) == 1
        assert not isinstance(ensure_result[0], BaseException)
        assert len(user_result) == 1
        assert isinstance(user_result[0], DaemonRequestError)
        assert user_result[0].code == ipc_errors.AGENT_EXISTS
        agents = list(app.agents.list())
        assert [agent.actor for agent in agents] == ["mobe"]
        assert agents[0].is_main is True
    finally:
        app._close()
        app._close_home_lease()


def test_concurrent_ensure_waits_for_user_create_and_takes_next_name(
    tmp_path, monkeypatch
):
    home, state = prepare_bound_home(tmp_path, monkeypatch)
    app = open_bound_app(home, state)
    try:
        provisioner = app._agent_registry.home_provisioner
        original_provision = provisioner.provision_claimed
        original_lock = app._main_agent_lock
        entered = threading.Event()
        ensure_waiting = threading.Event()
        release = threading.Event()
        first_call = True
        user_tid: list[int] = []

        def pause_first_provision(receipt):
            nonlocal first_call
            if first_call:
                first_call = False
                entered.set()
                assert release.wait(5.0)
            return original_provision(receipt)

        def track_lock():
            if user_tid and threading.get_ident() != user_tid[0]:
                ensure_waiting.set()
            return original_lock()

        monkeypatch.setattr(provisioner, "provision_claimed", pause_first_provision)
        monkeypatch.setattr(app, "_main_agent_lock", track_lock)

        ensure_result: list[object] = []
        user_result: list[object] = []

        def run_user():
            user_tid.append(threading.get_ident())
            try:
                user_result.append(public_create(app, {"name": "mobe"}))
            except BaseException as error:  # noqa: BLE001
                user_result.append(error)

        def run_ensure():
            assert entered.wait(5.0)
            try:
                ensure_result.append(app._ensure_main_agent())
            except BaseException as error:  # noqa: BLE001
                ensure_result.append(error)

        user_thread = threading.Thread(target=run_user)
        ensure_thread = threading.Thread(target=run_ensure)
        user_thread.start()
        ensure_thread.start()
        assert entered.wait(5.0)
        assert ensure_waiting.wait(5.0)
        release.set()
        user_thread.join(timeout=10.0)
        ensure_thread.join(timeout=10.0)
        assert not user_thread.is_alive()
        assert not ensure_thread.is_alive()

        assert len(user_result) == 1
        assert not isinstance(user_result[0], BaseException)
        assert len(ensure_result) == 1
        assert not isinstance(ensure_result[0], BaseException)
        assert app.agents.require("mobe").is_main is False
        assert app.agents.require("mobe-2").is_main is True
    finally:
        app._close()
        app._close_home_lease()


def asked(tmp_path, label, **extra):
    cwd = tmp_path / label
    cwd.mkdir(exist_ok=True)
    return {"name": "worker", "cwd": str(cwd), "provider": f"{label}-provider", "model": f"{label}-model",
            "preferredHarness": "pi", **extra}


def interrupted_create(app, monkeypatch, params):
    with monkeypatch.context() as interrupted:
        interrupted.setattr(
            app._agent_registry,
            "commit_create_record",
            lambda reservation, receipt: (_ for _ in ()).throw(
                sqlite3.OperationalError("crash before row commit")
            ),
        )
        with pytest.raises(Exception):
            public_create(app, params)
    assert app.agents.current("worker") is None
    return pending_create_payload(app, "worker")


def assert_settings(app, params, reserved, agents=None):
    """Read through the app's view unless the create under test went to the registry directly."""
    agent = (agents or app.agents).require("worker")
    assert (agent.cwd, agent.provider, agent.model) == (params["cwd"], params["provider"], params["model"])
    assert (agent.entity_token, agent.created_at_ms) == (reserved["entityToken"], reserved["createdAtMs"])
    return agent


@pytest.mark.parametrize("extra", [{}, {"preferredHarness": "claude", "harness": "claude"}], ids=["plain", "with-harness"])
def test_a_different_request_gets_its_own_settings(app, tmp_path, monkeypatch, extra):
    reserved = interrupted_create(app, monkeypatch, asked(tmp_path, "first"))["agent"]
    second = asked(tmp_path, "second", **extra)
    public_create(app, second)
    assert assert_settings(app, second, reserved).preferred_harness == second["preferredHarness"]


def test_the_same_request_goes_on_with_the_same_record(app, tmp_path, monkeypatch):
    params = asked(tmp_path, "first")
    reserved = interrupted_create(app, monkeypatch, params)["agent"]
    monkeypatch.setattr(app._agent_registry, "_clock", lambda: reserved["createdAtMs"] + 60_000)
    public_create(app, params)
    stored = app.agents.require("worker").to_json()
    assert {key: stored[key] for key in reserved} == reserved


def test_a_reservation_without_a_pending_effect_gets_the_new_settings(app, tmp_path, monkeypatch):
    payload = interrupted_create(app, monkeypatch, asked(tmp_path, "first"))
    registry = app._agent_registry
    with registry._lock, registry._db:
        registry._record_home_resource_locked(HomeReceipt.from_json(payload["replacement"]), False)
        registry._db.execute(
            "DELETE FROM lifecycle_resources WHERE resource_key = ?", ("agent-home-effect:create:worker",)
        )
    second = asked(tmp_path, "second")
    public_create(app, second)
    assert_settings(app, second, payload["agent"])


def test_a_second_interruption_leaves_the_third_request_in_charge(app, tmp_path, monkeypatch):
    first = interrupted_create(app, monkeypatch, asked(tmp_path, "first"))
    second = interrupted_create(app, monkeypatch, asked(tmp_path, "second"))
    kept = ("replacement", "revoked", "priorHome", "priorHomeActive")
    assert [second[key] for key in kept] == [first[key] for key in kept]
    assert second["agent"]["model"] == "second-model"
    third = asked(tmp_path, "third")
    public_create(app, third)
    assert_settings(app, third, first["agent"])


def test_a_failure_after_changed_settings_clears_the_reservation(app, tmp_path, monkeypatch):
    interrupted_create(app, monkeypatch, asked(tmp_path, "first"))
    with monkeypatch.context() as failing:
        failing.setattr(
            app._agent_registry.home_provisioner,
            "provision_claimed",
            lambda receipt: (_ for _ in ()).throw(AgentHomeError("operation-pending", "worker", "test")),
        )
        with pytest.raises(Exception):
            public_create(app, asked(tmp_path, "second"))
    left = app._agent_registry._db.execute(
        "SELECT resource_key FROM lifecycle_resources WHERE resource_key IN (?, ?)",
        ("agent-home-effect:create:worker", "agent-record:worker"),
    ).fetchall()
    assert not left and app.agents.current("worker") is None


def test_a_renamed_machine_keeps_the_reserved_address_consistent(app, tmp_path, monkeypatch):
    params = asked(tmp_path, "first")
    reserved = interrupted_create(app, monkeypatch, params)["agent"]
    monkeypatch.setattr(app._agent_registry, "machine", "renamed-machine")
    public_create(app, params)
    stored = app.agents.require("worker")
    assert (stored.uri, stored.owner, stored.machine) == (reserved["uri"], reserved["owner"], reserved["machine"])


def unreserved(app, payload):
    """Leave what an interrupted create without a claim row leaves: a ready home and the record."""
    registry = app._agent_registry
    with registry._lock, registry._db:
        registry._record_home_resource_locked(HomeReceipt.from_json(payload["replacement"]), False)
        registry._db.execute(
            "DELETE FROM lifecycle_resources WHERE resource_key = ?", ("agent-home-effect:create:worker",)
        )


@pytest.mark.parametrize("path", ["actor", "registry"])
def test_both_create_paths_take_the_new_config_and_harness_args(app, tmp_path, monkeypatch, path):
    reserved = interrupted_create(app, monkeypatch, asked(tmp_path, "first"))
    unreserved(app, reserved)
    source = tmp_path / "config"
    source.mkdir()
    agents = app.agents if path == "actor" else app._agent_registry
    create = agents.create
    second = asked(tmp_path, "second")
    create(
        "worker", cwd=second["cwd"], provider=second["provider"], model=second["model"],
        config=AgentConfig(source=str(source)).to_json(), harness_args={"pi": ("--second",)},
        preferred_harness="pi",
    )
    agent = assert_settings(app, second, reserved["agent"], agents)
    assert agent.config.source == str(source) and agent.harness_args == {"pi": ("--second",)}


@pytest.mark.parametrize("claimed", [False, True], ids=["no-claim-row", "claim-row"])
def test_a_cancelled_retry_leaves_the_name_usable_and_the_files(app, tmp_path, monkeypatch, claimed):
    reserved = interrupted_create(app, monkeypatch, asked(tmp_path, "first"))
    unreserved(app, reserved)
    kept = app._agent_registry.home_provisioner.agents_root / "worker" / "workspace" / "kept"
    kept.parent.mkdir(exist_ok=True, mode=0o700)
    kept.write_text("user file")
    if claimed:
        interrupted_create(app, monkeypatch, asked(tmp_path, "second"))
    with monkeypatch.context() as failing:
        failing.setattr(
            app._agent_registry.home_provisioner,
            "provision_claimed",
            lambda receipt: (_ for _ in ()).throw(AgentHomeError("operation-pending", "worker", "test")),
        )
        with pytest.raises(Exception):
            public_create(app, asked(tmp_path, "failed"))
    assert app.agents.current("worker") is None
    third = asked(tmp_path, "third")
    public_create(app, third)
    assert_settings(app, third, reserved["agent"])
    assert kept.read_text() == "user file"
