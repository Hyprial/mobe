# Decision record (file header; no inline comments by repository rule):
# - Deterministic regressions for moving temporary OrgFS join cleanup
#   (StateSpaces.abandon_join drain loop and EffectLane.close Thread.join) off
#   actor turns without modifying TurnGuard, ledgers or allowlists.
# - Reuses the active pytest TurnGuard plugin when MOBE_TURN_GUARD=observe is
#   enabled instead of installing a nested TurnGuard over it; installs a local
#   TurnGuard only when running plain pytest without the plugin.
# - Gates on any new production wait in the rollback chain (including Event.wait,
#   Condition.wait, time.sleep, Thread.join, Queue.get, Future.result, Popen.wait),
#   while excluding fixture-only held-turn waits, and pins actual safety and
#   request outcomes: drain/stop before discard, immediate & concurrent retry,
#   replacement protection, timeout followed by settlement without shutdown,
#   discard failure, simultaneous complete_join/abandon_join and shutdown.
"""Deterministic regressions for off-turn OrgFS abandon_join cleanup."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from mobe.core.domain.cells.kinds.org.network.ipc import (
    ipc_org_create,
    ipc_org_invite,
    ipc_org_join,
)
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.stores import JOIN_MARKER
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs
from mobe.core.engine import turn_observer
from mobe.kernel import ActorSpec, AdmissionResult, DaemonRequestError, atomic_json_write, create_actor_host
from tests.daemon.cells.runtime.cell_runtime_support import uid_for
from tests.daemon.org.cell_actor.replica_support import (
    _redemption_pair as _linked_redemption_pair,
)
from tests.daemon.org.cell_actor.test_org_cell_actor import (
    ALICE_DEVICE_UID,
    BOB_DEVICE_UID,
    _OrgApp,
)
from tests.support.turn_guard import TurnGuard
from tests.support.turn_guard.plugin import ACTIVE as ACTIVE_TURN_GUARDS
from tests.support.org_keys import create_params, org_key

OWNER = "owner@example"
BOB = "bob@example"

_ROLLBACK_CHAIN_PATHS = (
    "src/mobe/core/edge/adapters/storage/replicated_spaces/document/coordinator/spaces.py",
    "src/mobe/core/edge/adapters/storage/replicated_spaces/document/effects.py",
    "src/mobe/core/edge/adapters/storage/replicated_spaces/composition/state/sync.py",
    "src/mobe/core/engine/effects.py",
)

_redemption_pair = partial(
    _linked_redemption_pair,
    app_type=_OrgApp,
    owner=OWNER,
    owner_uid=uid_for(f"user:{OWNER}"),
    owner_device_uid=ALICE_DEVICE_UID,
    member_owner=BOB,
    member_uid=uid_for(f"user:{BOB}"),
    member_device_uid=BOB_DEVICE_UID,
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def _wait_until(predicate: Any, *, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


def _snapshot_guard_sites(guard: TurnGuard) -> dict[tuple[Any, ...], int]:
    with guard._lock:
        return {key: entry[0] for key, entry in guard.sites.items()}


@contextmanager
def _active_turn_guard() -> Iterator[tuple[TurnGuard, dict[tuple[Any, ...], int]]]:
    """Reuse the pytest plugin TurnGuard when active, else install a local one."""

    if ACTIVE_TURN_GUARDS:
        guard = ACTIVE_TURN_GUARDS[0].guard
        yield guard, _snapshot_guard_sites(guard)
        return
    previous_wrapper = turn_observer._wrapper
    guard = TurnGuard(_repo_root(), threshold=0.0)
    guard.install()
    try:
        yield guard, {}
    finally:
        guard.uninstall()
        if previous_wrapper is not None:
            turn_observer.install(previous_wrapper)


def _new_rollback_waits(
    guard: TurnGuard,
    baseline: dict[tuple[Any, ...], int],
    *,
    any_site_for_actor: str | None = None,
) -> list[tuple[tuple[Any, ...], int, float]]:
    """Return any new production waits in the rollback chain or on ``any_site_for_actor``."""

    with guard._lock:
        return [
            (key, entry[0] - baseline.get(key, 0), round(entry[2], 6))
            for key, entry in guard.sites.items()
            if entry[0] > baseline.get(key, 0)
            and (
                key[1] in _ROLLBACK_CHAIN_PATHS
                or (any_site_for_actor is not None and key[0] == any_site_for_actor)
            )
        ]


def _run_in_actor_turn(host: Any, actor_name: str, action: Any) -> Any:
    """Execute ``action`` inside a serial actor turn and return its result."""

    result_box: dict[str, Any] = {}
    done = threading.Event()

    def handle(_command: object) -> None:
        try:
            result_box["value"] = action()
        except BaseException as error:
            result_box["error"] = error
        finally:
            done.set()

    cell = host.spawn(
        ActorSpec(
            actor_name,
            lambda: handle,
            mailbox_capacity=8,
            supervision_profile="state_authority",
        )
    )
    try:
        cell.tell("run")
        assert done.wait(timeout=10.0)
    finally:
        cell.stop(timeout=5.0)
    if "error" in result_box:
        raise result_box["error"]
    return result_box.get("value")


def _seed_pending_join_with_held_work(
    facade: LocalOrgFs,
    space_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, Any]:
    """Begin a temporary join and hold controlled work in both owner actor and effect lane."""

    facade.begin_join(space_id)
    facade._ensure_space_state_owner(space_id)

    effect_started = threading.Event()
    release_effect = threading.Event()
    turn_started = threading.Event()
    release_turn = threading.Event()

    original_execute = facade._execute_space_state
    original_on_command = facade._on_space_state_command
    held_effect_once = {"done": False}
    held_turn_once = {"done": False}

    def wrapped_execute(target_space: str, command: Any) -> Any:
        if target_space == space_id and not held_effect_once["done"]:
            held_effect_once["done"] = True
            effect_started.set()
            release_effect.wait(timeout=10.0)
        return original_execute(target_space, command)

    def wrapped_on_command(target_space: str, *args: Any, **kwargs: Any) -> Any:
        if target_space == space_id and effect_started.is_set() and not held_turn_once["done"]:
            held_turn_once["done"] = True
            turn_started.set()
            release_turn.wait(timeout=10.0)
        return original_on_command(target_space, *args, **kwargs)

    monkeypatch.setattr(facade, "_execute_space_state", wrapped_execute)
    monkeypatch.setattr(facade, "_on_space_state_command", wrapped_on_command)

    pool = ThreadPoolExecutor(max_workers=2)
    first_future = pool.submit(facade.mkdir, space_id, "held-in-flight")
    assert effect_started.wait(timeout=5.0)
    second_future = pool.submit(facade.mkdir, space_id, "held-in-turn")
    assert turn_started.wait(timeout=5.0)
    owner = facade._space_state_owners[space_id]
    return {
        "owner": owner,
        "effect_started": effect_started,
        "release_effect": release_effect,
        "turn_started": turn_started,
        "release_turn": release_turn,
        "futures": (first_future, second_future),
        "pool": pool,
    }


def test_in_turn_org_join_rollback_moves_drain_and_effect_close_off_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release_turn = threading.Event()
    release_effect = threading.Event()
    in_flight_pool: ThreadPoolExecutor | None = None
    in_flight_futures: list[Any] = []
    with _active_turn_guard() as (guard, baseline):
        try:
            with _redemption_pair(tmp_path) as (owner, bob):
                created = ipc_org_create(owner, create_params(org_key("acme")))
                acl_space_id = created["aclSpaceId"]
                invite = ipc_org_invite(owner, {"org": org_key("acme")})
                owner_fs = owner._runtime.facade
                bob_fs = bob._runtime.facade
                real_invite = owner_fs.invite_if_member_row

                def invite_with_acl_failure(space_id, user, mode, *, expected, added_at):
                    if space_id == acl_space_id:
                        raise OrgFsError("store-failed")
                    return real_invite(space_id, user, mode, expected=expected, added_at=added_at)

                effect_started = threading.Event()
                turn_started = threading.Event()
                abandon_entered = threading.Event()
                discard_called = threading.Event()
                join_returned = threading.Event()
                discard_saw_owner_stopped: list[bool] = []
                captured_owner: list[Any] = []
                abandon_waits: list[Any] = []
                hold_armed = threading.Event()
                held_effect_once = {"done": False}
                held_turn_once = {"done": False}

                original_execute = bob_fs._execute_space_state
                original_on_command = bob_fs._on_space_state_command
                original_complete_join = bob_fs.complete_join
                original_abandon_join = bob_fs.abandon_join
                original_store_discard = bob_fs._store_discard

                def wrapped_execute(target_space: str, command: Any) -> Any:
                    if (
                        target_space == acl_space_id
                        and hold_armed.is_set()
                        and not held_effect_once["done"]
                    ):
                        held_effect_once["done"] = True
                        effect_started.set()
                        release_effect.wait(timeout=10.0)
                    return original_execute(target_space, command)

                def wrapped_on_command(target_space: str, *args: Any, **kwargs: Any) -> Any:
                    if (
                        target_space == acl_space_id
                        and hold_armed.is_set()
                        and effect_started.is_set()
                        and not held_turn_once["done"]
                    ):
                        held_turn_once["done"] = True
                        turn_started.set()
                        release_turn.wait(timeout=10.0)
                    return original_on_command(target_space, *args, **kwargs)

                in_flight_pool = ThreadPoolExecutor(max_workers=2)

                def wrapped_complete_join(space_id: str, *args: Any, **kwargs: Any) -> Any:
                    try:
                        return original_complete_join(space_id, *args, **kwargs)
                    except OrgFsError:
                        if space_id == acl_space_id and not hold_armed.is_set():
                            hold_armed.set()
                            captured_owner.append(bob_fs._space_state_owners[acl_space_id])
                            in_flight_futures.append(
                                in_flight_pool.submit(bob_fs.mkdir, acl_space_id, "held-effect")
                            )
                            assert effect_started.wait(timeout=5.0)
                            in_flight_futures.append(
                                in_flight_pool.submit(bob_fs.mkdir, acl_space_id, "held-turn")
                            )
                            assert turn_started.wait(timeout=5.0)
                        raise

                def wrapped_abandon_join(space_id: str, *args: Any, **kwargs: Any) -> bool:
                    before = _snapshot_guard_sites(guard)
                    if space_id == acl_space_id:
                        abandon_entered.set()
                    try:
                        return original_abandon_join(space_id, *args, **kwargs)
                    finally:
                        if space_id == acl_space_id:
                            abandon_waits.extend(
                                _new_rollback_waits(
                                    guard, before, any_site_for_actor="org-cell-group-acme"
                                )
                            )

                def wrapped_store_discard(space_id: str) -> None:
                    if space_id == acl_space_id and captured_owner:
                        discard_saw_owner_stopped.append(captured_owner[0].effects.stopped())
                        discard_called.set()
                    if original_store_discard is not None:
                        original_store_discard(space_id)

                monkeypatch.setattr(bob_fs, "_execute_space_state", wrapped_execute)
                monkeypatch.setattr(bob_fs, "_on_space_state_command", wrapped_on_command)
                monkeypatch.setattr(bob_fs, "complete_join", wrapped_complete_join)
                monkeypatch.setattr(bob_fs, "abandon_join", wrapped_abandon_join)
                monkeypatch.setattr(bob_fs, "_store_discard", wrapped_store_discard)

                def run_join() -> DaemonRequestError:
                    try:
                        ipc_org_join(bob, {"link": invite["link"]})
                    except DaemonRequestError as error:
                        return error
                    finally:
                        join_returned.set()
                    raise AssertionError("expected ipc_org_join to fail with not-a-member")

                with monkeypatch.context() as patch:
                    patch.setattr(owner_fs, "invite_if_member_row", invite_with_acl_failure)
                    patch.setattr("mobe.core.domain.cells.kinds.org.network.tailnet.budget.SEAT_WAIT_SECONDS", 0.0)
                    with ThreadPoolExecutor(max_workers=1) as caller_pool:
                        join_future = caller_pool.submit(run_join)
                        assert abandon_entered.wait(timeout=5.0)
                        returned_while_held = join_returned.wait(timeout=0.15)
                        if not returned_while_held:
                            release_turn.set()
                            time.sleep(0.03)
                            release_effect.set()
                        join_error = join_future.result(timeout=10.0)

                assert join_error.code == "not-a-member"
                assert abandon_waits == [], f"in-turn waits during abandon_join: {abandon_waits}"
                rollback_waits = _new_rollback_waits(guard, baseline)
                assert rollback_waits == [], f"forbidden rollback waits recorded: {rollback_waits}"
                assert returned_while_held, "org-cell turn blocked waiting for abandon_join drain/close"
                assert not discard_called.is_set(), (
                    "temporary store discarded before in-flight work drained"
                )
                assert (bob._runtime._spaces_root / acl_space_id).exists()
                assert acl_space_id not in {space.space_id for space in bob_fs.spaces()}
                with pytest.raises(OrgFsError) as hidden:
                    bob_fs.status(acl_space_id)
                assert hidden.value.code == "unknown-space"

                release_turn.set()
                release_effect.set()
                for future in in_flight_futures:
                    with pytest.raises(OrgFsError):
                        future.result(timeout=5.0)

                assert discard_called.wait(timeout=5.0), (
                    "off-turn cleanup did not discard temporary store"
                )
                assert discard_saw_owner_stopped == [True]
                assert _wait_until(lambda: not (bob._runtime._spaces_root / acl_space_id).exists())
                assert captured_owner[0].effects.stopped()

                bob._await_forwarding_reconcile("org-join", timeout=1.0)
                joined = ipc_org_join(bob, {"link": invite["link"]})
                assert joined["spaceId"] == created["spaceId"]
                assert {space.space_id for space in bob_fs.spaces()} == {
                    created["spaceId"],
                    acl_space_id,
                }
                assert {m.user: m.mode for m in bob_fs.members(acl_space_id)}[f"user:{BOB}"] == "ro"
                assert _new_rollback_waits(guard, baseline) == []
        finally:
            release_turn.set()
            release_effect.set()
            if in_flight_pool is not None:
                in_flight_pool.shutdown(wait=True)


def test_in_turn_abandon_retry_concurrency_and_replacement_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = create_actor_host()
    runtime = OrgFsRuntime(tmp_path / "member-state", node_id="node-b", author=f"user:{BOB}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    facade = runtime.facade
    space_id = "11111111-1111-4111-8111-111111111111"
    held: dict[str, Any] | None = None
    with _active_turn_guard() as (guard, baseline):
        try:
            held = _seed_pending_join_with_held_work(facade, space_id, monkeypatch)
            discard_called = threading.Event()
            abandon_returned = threading.Event()
            original_discard = facade._store_discard

            def recording_discard(target: str) -> None:
                if target == space_id:
                    discard_called.set()
                if original_discard is not None:
                    original_discard(target)

            monkeypatch.setattr(facade, "_store_discard", recording_discard)

            def abandon_in_turn() -> bool:
                try:
                    return _run_in_actor_turn(
                        host, "org-cell-retry-test", lambda: facade.abandon_join(space_id, 5.0)
                    )
                finally:
                    abandon_returned.set()

            with ThreadPoolExecutor(max_workers=1) as caller_pool:
                abandon_future = caller_pool.submit(abandon_in_turn)
                returned_while_held = abandon_returned.wait(timeout=0.15)
                if not returned_while_held:
                    held["release_turn"].set()
                    time.sleep(0.03)
                    held["release_effect"].set()
                assert abandon_future.result(timeout=10.0) is True

            assert _new_rollback_waits(guard, baseline, any_site_for_actor="org-cell-retry-test") == []
            assert returned_while_held, "actor turn blocked waiting for abandon_join"
            assert not discard_called.is_set()
            with pytest.raises(OrgFsError):
                facade.begin_join(space_id)
            with pytest.raises(OrgFsError) as hidden:
                facade.read_space_members(space_id)
            assert hidden.value.code == "unknown-space"

            held["release_turn"].set()
            held["release_effect"].set()
            for future in held["futures"]:
                with pytest.raises(OrgFsError):
                    future.result(timeout=5.0)
            assert discard_called.wait(timeout=5.0)
            assert _wait_until(
                lambda: not (runtime._spaces_root / space_id).exists()
                and not facade._has_pending_abandon(space_id)
            )
            assert held["owner"].effects.stopped()

            start_barrier = threading.Barrier(2)
            outcomes: list[object] = []
            outcomes_lock = threading.Lock()

            def try_begin() -> None:
                start_barrier.wait(timeout=5.0)
                try:
                    facade.begin_join(space_id)
                    outcome: object = "ok"
                except OrgFsError as error:
                    outcome = error.code
                with outcomes_lock:
                    outcomes.append(outcome)

            with ThreadPoolExecutor(max_workers=2) as race_pool:
                f1 = race_pool.submit(try_begin)
                f2 = race_pool.submit(try_begin)
                f1.result(timeout=5.0)
                f2.result(timeout=5.0)

            assert sorted(str(item) for item in outcomes) == ["already-exists", "ok"]
            replacement_dir = runtime._spaces_root / space_id
            assert replacement_dir.is_dir()

            owner_fs = LocalOrgFs(author=f"user:{BOB}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
            created = owner_fs.create_space("replacement", space_id=space_id)
            owner_fs.write_text(created.space_id, "replacement.md", "fresh-data")
            mine = facade.sync_host(space_id)
            theirs = owner_fs.sync_host(space_id)
            for doc_id in ("meta", "tree"):
                found = theirs.read_update(doc_id, b"\x00")
                assert found is not None
                mine.apply_remote(doc_id, found[0], found[1], "node-owner")

            confirm_entered = threading.Event()
            release_confirm = threading.Event()

            def held_confirm() -> None:
                confirm_entered.set()
                assert release_confirm.wait(timeout=5.0)

            with ThreadPoolExecutor(max_workers=1) as confirm_pool:
                complete_future = confirm_pool.submit(
                    facade.complete_join, space_id, confirm=held_confirm
                )
                assert confirm_entered.wait(timeout=5.0)
                assert _run_in_actor_turn(
                    host, "org-cell-retry-test", lambda: facade.abandon_join(space_id)
                ) is False
                release_confirm.set()
                info = complete_future.result(timeout=5.0)

            assert info.space_id == space_id
            assert facade.abandon_join(space_id) is False
            assert replacement_dir.is_dir()
            assert space_id in {space.space_id for space in facade.spaces()}
            assert _new_rollback_waits(guard, baseline, any_site_for_actor="org-cell-retry-test") == []
            owner_fs.close_effects(timeout=5.0)
        finally:
            if held is not None:
                held["release_turn"].set()
                held["release_effect"].set()
                held["pool"].shutdown(wait=False)
            runtime.close()
            host.shutdown(timeout=5.0)


def test_in_turn_abandon_timeout_settles_without_shutdown_and_guards_shutdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = create_actor_host()
    runtime = OrgFsRuntime(tmp_path / "settle-state", node_id="node-b", author=f"user:{BOB}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    facade = runtime.facade
    space_id = "22222222-2222-4222-8222-222222222222"
    held: dict[str, Any] | None = None
    with _active_turn_guard() as (guard, baseline):
        try:
            held = _seed_pending_join_with_held_work(facade, space_id, monkeypatch)
            discard_called = threading.Event()
            original_discard = facade._store_discard

            def tracking_discard(target: str) -> None:
                if target == space_id:
                    discard_called.set()
                if original_discard is not None:
                    original_discard(target)

            monkeypatch.setattr(facade, "_store_discard", tracking_discard)
            assert _run_in_actor_turn(
                host, "org-cell-settle-test", lambda: facade.abandon_join(space_id, 0.05)
            ) is True
            assert _new_rollback_waits(guard, baseline, any_site_for_actor="org-cell-settle-test") == []
            time.sleep(0.1)
            assert not discard_called.is_set(), "store discarded while in-flight work was still running"
            assert (runtime._spaces_root / space_id).exists()
            with pytest.raises(OrgFsError):
                facade.begin_join(space_id)

            held["release_turn"].set()
            held["release_effect"].set()
            for future in held["futures"]:
                with pytest.raises(OrgFsError):
                    future.result(timeout=5.0)

            assert discard_called.wait(timeout=5.0), (
                "timed-out abandon did not settle once work finished without shutdown"
            )
            assert _wait_until(lambda: not (runtime._spaces_root / space_id).exists())
            assert held["owner"].effects.stopped()
            facade.begin_join(space_id)
            assert facade.abandon_join(space_id) is True
            assert not (runtime._spaces_root / space_id).exists()
            assert _new_rollback_waits(guard, baseline, any_site_for_actor="org-cell-settle-test") == []
        finally:
            if held is not None:
                held["release_turn"].set()
                held["release_effect"].set()
                held["pool"].shutdown(wait=False)
            runtime.close()
            host.shutdown(timeout=5.0)

    host2 = create_actor_host()
    runtime2 = OrgFsRuntime(tmp_path / "shutdown-state", node_id="node-b", author=f"user:{BOB}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    facade2 = runtime2.facade
    space_id2 = "33333333-3333-4333-8333-333333333333"
    held2: dict[str, Any] | None = None
    try:
        held2 = _seed_pending_join_with_held_work(facade2, space_id2, monkeypatch)
        assert _run_in_actor_turn(
            host2, "org-cell-shutdown-test", lambda: facade2.abandon_join(space_id2, 0.05)
        ) is True
        time.sleep(0.1)
        assert (runtime2._spaces_root / space_id2).exists()
        assert facade2.close_effects(timeout=0.05) is False

        held2["release_turn"].set()
        held2["release_effect"].set()
        for future in held2["futures"]:
            with pytest.raises(OrgFsError):
                future.result(timeout=5.0)

        assert facade2.close_effects(timeout=5.0) is True
        assert held2["owner"].effects.stopped()
    finally:
        if held2 is not None:
            held2["release_turn"].set()
            held2["release_effect"].set()
            held2["pool"].shutdown(wait=False)
        runtime2.close()
        host2.shutdown(timeout=5.0)

    host3 = create_actor_host()
    runtime3 = OrgFsRuntime(tmp_path / "discard-fail-state", node_id="node-b", author=f"user:{BOB}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    facade3 = runtime3.facade
    space_id3 = "44444444-4444-4444-8444-444444444444"
    held3: dict[str, Any] | None = None
    try:
        held3 = _seed_pending_join_with_held_work(facade3, space_id3, monkeypatch)
        discard_attempted = threading.Event()

        def failing_discard(_target: str) -> None:
            discard_attempted.set()
            raise RuntimeError("discard refused")

        monkeypatch.setattr(facade3, "_store_discard", failing_discard)
        assert _run_in_actor_turn(
            host3, "org-cell-discard-fail-test", lambda: facade3.abandon_join(space_id3, 5.0)
        ) is True
        held3["release_turn"].set()
        held3["release_effect"].set()
        for future in held3["futures"]:
            with pytest.raises(OrgFsError):
                future.result(timeout=5.0)

        assert discard_attempted.wait(timeout=5.0)
        assert _wait_until(lambda: held3["owner"].effects.stopped())
        assert facade3.close_effects(timeout=5.0) is True
    finally:
        if held3 is not None:
            held3["release_turn"].set()
            held3["release_effect"].set()
            held3["pool"].shutdown(wait=False)
        runtime3.close()
        host3.shutdown(timeout=5.0)


def test_in_turn_join_retry_respects_pending_abandon_fence_without_deleting_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = create_actor_host()
    owner_rt = OrgFsRuntime(tmp_path / "owner-state", node_id="node-a", author=f"user:{OWNER}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    member_rt = OrgFsRuntime(tmp_path / "member-state", node_id="node-b", author=f"user:{BOB}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    facade = member_rt.facade
    created = owner_rt.facade.create_space(org_key("retry"))
    space_id = created.space_id
    owner_rt.facade.invite(space_id, f"user:{BOB}", "rw")
    owner_rt.facade.write_text(space_id, "ready.md", "joined-after-release")
    held: dict[str, Any] | None = None
    held_leftover: dict[str, Any] | None = None
    with _active_turn_guard() as (guard, baseline):
        try:
            held = _seed_pending_join_with_held_work(facade, space_id, monkeypatch)
            space_dir = member_rt._spaces_root / space_id
            atomic_json_write(space_dir / JOIN_MARKER, {"spaceId": space_id})
            original_store = member_rt.stores.get(space_id)
            assert original_store is not None

            assert _run_in_actor_turn(
                host, "org-cell-leftover-test", lambda: facade.abandon_join(space_id, 5.0)
            ) is True

            with pytest.raises(OrgFsError) as blocked:
                _run_in_actor_turn(
                    host, "org-cell-leftover-test", lambda: member_rt._join_sync(space_id)
                )
            assert blocked.value.code == "unavailable"
            assert (blocked.value.details.get("reason"), blocked.value.details.get("cleanupRunning")) == ("join-incomplete", True)
            assert space_dir.is_dir(), "directory removed while abandoned owner still held"
            assert (space_dir / JOIN_MARKER).exists()
            assert member_rt.stores.get(space_id) is original_store
            assert not original_store._closed
            assert (
                _new_rollback_waits(guard, baseline, any_site_for_actor="org-cell-leftover-test")
                == []
            )

            retired = space_dir.with_name(f".discard-{space_id}")
            renamed = threading.Event()
            release_discard = threading.Event()
            remove = member_rt._remove_fenced_tree

            def remove_after_check(fence, target_id):
                if fence.path == retired:
                    renamed.set()
                    assert release_discard.wait(10.0)
                remove(fence, target_id)

            monkeypatch.setattr(member_rt, "_remove_fenced_tree", remove_after_check)
            try:
                held["release_turn"].set()
                held["release_effect"].set()
                for future in held["futures"]:
                    with pytest.raises(OrgFsError):
                        future.result(timeout=5.0)
                assert renamed.wait(5.0)
                assert retired.is_dir()
                assert not space_dir.exists()
                with pytest.raises(OrgFsError) as discarding:
                    _run_in_actor_turn(host, "org-cell-leftover-test", lambda: member_rt._join_sync(space_id))
                assert discarding.value.code == "unavailable"
                assert discarding.value.details.get("reason") == "join-incomplete"
            finally:
                release_discard.set()
            assert held["owner"].effects.stopped()

            monkeypatch.setattr(member_rt, "_holder_candidates", lambda: ("node-a",))

            def fake_fill(target_space: str, _holders: list[str]) -> tuple[Any, str]:
                mine = facade.sync_host(target_space)
                theirs = owner_rt.facade.sync_host(target_space)
                for doc_id in ("meta", "tree"):
                    found = theirs.read_update(doc_id, b"\x00")
                    assert found is not None
                    mine.apply_remote(doc_id, found[0], found[1], "node-a")
                info = facade.complete_join(
                    target_space, confirm=lambda: member_rt._drop_join_marker(target_space)
                )
                return info, "node-a"

            monkeypatch.setattr(member_rt, "_fill_joined_space", fake_fill)
            joined = member_rt.join(space_id)
            assert joined.space_id == space_id
            assert space_id in {space.space_id for space in facade.spaces()}
            assert space_dir.is_dir()
            assert not (space_dir / JOIN_MARKER).exists()

            leftover_id = owner_rt.facade.create_space("group-leftover").space_id
            held_leftover = _seed_pending_join_with_held_work(facade, leftover_id, monkeypatch)
            leftover_dir = member_rt._spaces_root / leftover_id
            atomic_json_write(leftover_dir / JOIN_MARKER, {"spaceId": leftover_id})
            leftover_store = member_rt.stores.get(leftover_id)
            assert leftover_store is not None

            with pytest.raises(OrgFsError) as blocked_leftover:
                _run_in_actor_turn(
                    host, "org-cell-leftover-test", lambda: member_rt._join_sync(leftover_id)
                )
            assert blocked_leftover.value.code == "unavailable"
            assert blocked_leftover.value.details.get("reason") == "join-incomplete"
            assert leftover_dir.is_dir(), "leftover directory removed before owner stopped"
            assert member_rt.stores.get(leftover_id) is leftover_store
            assert not leftover_store._closed
            assert (
                _new_rollback_waits(guard, baseline, any_site_for_actor="org-cell-leftover-test")
                == []
            )

            held_leftover["release_turn"].set()
            held_leftover["release_effect"].set()
            for future in held_leftover["futures"]:
                with pytest.raises(OrgFsError):
                    future.result(timeout=5.0)
            assert _wait_until(lambda: not leftover_dir.exists())
            assert held_leftover["owner"].effects.stopped()
        finally:
            if held is not None:
                held["release_turn"].set()
                held["release_effect"].set()
                held["pool"].shutdown(wait=False)
            if held_leftover is not None:
                held_leftover["release_turn"].set()
                held_leftover["release_effect"].set()
                held_leftover["pool"].shutdown(wait=False)
            member_rt.close()
            owner_rt.close()
            host.shutdown(timeout=5.0)


def test_overloaded_abandon_lane_recovers_on_retry_without_exposing_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = create_actor_host()
    runtime = OrgFsRuntime(tmp_path / "overload-state", node_id="node-b", author=f"user:{BOB}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    facade = runtime.facade
    space_id = "55555555-5555-4555-8555-555555555555"
    with _active_turn_guard() as (guard, baseline):
        try:
            facade.begin_join(space_id)
            facade._ensure_space_state_owner(space_id)
            space_dir = runtime._spaces_root / space_id
            atomic_json_write(space_dir / JOIN_MARKER, {"spaceId": space_id})
            with facade._lock:
                lane = facade._ensure_abandon_lane_locked()
                facade._abandon_deferred = [SimpleNamespace(operation_id=f"filler-{i}") for i in range(32)]
            original_submit = lane.submit
            overloaded = {"active": True}

            def injected_submit(request: Any) -> AdmissionResult:
                if overloaded["active"]:
                    return AdmissionResult.OVERLOADED
                return original_submit(request)

            monkeypatch.setattr(lane, "submit", injected_submit)

            accepted = _run_in_actor_turn(
                host, "org-cell-overload-test", lambda: facade.abandon_join(space_id, 5.0)
            )
            assert accepted is False
            assert space_dir.is_dir()
            assert space_id not in {space.space_id for space in facade.spaces()}
            with pytest.raises(OrgFsError) as hidden:
                facade.status(space_id)
            assert hidden.value.code == "unknown-space"
            with pytest.raises(OrgFsError):
                _run_in_actor_turn(
                    host, "org-cell-overload-test", lambda: facade.begin_join(space_id)
                )

            with facade._lock:
                facade._abandon_deferred.clear()
            overloaded["active"] = False

            with pytest.raises(OrgFsError):
                _run_in_actor_turn(
                    host, "org-cell-overload-test", lambda: facade.begin_join(space_id)
                )
            assert _wait_until(
                lambda: not space_dir.exists() and not facade._has_pending_abandon(space_id)
            ), (
                "unscheduled pending abandon did not recover on retry after capacity returned"
            )
            facade.begin_join(space_id)
            assert facade.abandon_join(space_id) is True
            assert not space_dir.exists()
            assert (
                _new_rollback_waits(guard, baseline, any_site_for_actor="org-cell-overload-test")
                == []
            )
        finally:
            with facade._lock:
                facade._abandon_deferred.clear()
            runtime.close()
            host.shutdown(timeout=5.0)


def test_timed_out_abandon_recovers_after_overloaded_reschedule_without_busy_spin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = create_actor_host()
    runtime = OrgFsRuntime(tmp_path / "reschedule-ovl-state", node_id="node-b", author=f"user:{BOB}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    facade = runtime.facade
    space_id = "66666666-6666-4666-8666-666666666666"
    other_id = "77777777-7777-4777-8777-777777777777"
    held: dict[str, Any] | None = None
    with _active_turn_guard() as (guard, baseline):
        try:
            held = _seed_pending_join_with_held_work(facade, space_id, monkeypatch)
            space_dir = runtime._spaces_root / space_id
            atomic_json_write(space_dir / JOIN_MARKER, {"spaceId": space_id})

            assert _run_in_actor_turn(
                host, "org-cell-reschedule-test", lambda: facade.abandon_join(space_id, 0.05)
            ) is True
            with facade._lock:
                pending = facade._pending_abandons[space_id]
                lane = facade._ensure_abandon_lane_locked()
            assert pending.done.wait(timeout=5.0)
            assert pending.stopped is False
            assert space_dir.is_dir()

            submits_for_space: list[str] = []
            original_submit = lane.submit
            overloaded = {"active": False}

            def tracking_submit(request: Any) -> AdmissionResult:
                if getattr(request.payload, "space_id", None) == space_id:
                    submits_for_space.append(request.operation_id)
                if overloaded["active"]:
                    return AdmissionResult.OVERLOADED
                return original_submit(request)

            monkeypatch.setattr(lane, "submit", tracking_submit)

            facade.begin_join(other_id)
            facade._ensure_space_state_owner(other_id)
            assert facade.abandon_join(other_id, 5.0) is True
            assert _wait_until(lambda: not (runtime._spaces_root / other_id).exists())
            assert submits_for_space == [], (
                "completion pump busy-resubmitted a still-blocked timed-out owner"
            )

            overloaded["active"] = True
            with facade._lock:
                facade._abandon_deferred = [SimpleNamespace(operation_id=f"fill-{i}") for i in range(32)]

            held["release_turn"].set()
            held["release_effect"].set()
            for future in held["futures"]:
                with pytest.raises(OrgFsError):
                    future.result(timeout=5.0)
            assert _wait_until(lambda: held["owner"].effects.snapshot().outstanding == 0)

            with facade._lock:
                facade._abandon_deferred.clear()
            overloaded["active"] = False

            with pytest.raises(OrgFsError):
                _run_in_actor_turn(
                    host, "org-cell-reschedule-test", lambda: facade.begin_join(space_id)
                )
            assert _wait_until(
                lambda: not space_dir.exists() and not facade._has_pending_abandon(space_id)
            ), (
                "settled timed-out abandon did not recover on retry after OVERLOADED reschedule"
            )
            assert held["owner"].effects.stopped()
            facade.begin_join(space_id)
            assert facade.abandon_join(space_id) is True
            assert not space_dir.exists()
            assert (
                _new_rollback_waits(guard, baseline, any_site_for_actor="org-cell-reschedule-test")
                == []
            )
        finally:
            with facade._lock:
                facade._abandon_deferred.clear()
            if held is not None:
                held["release_turn"].set()
                held["release_effect"].set()
                held["pool"].shutdown(wait=False)
            runtime.close()
            host.shutdown(timeout=5.0)


def test_fast_timeout_abandon_completion_cannot_be_overwritten_by_post_submit_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = create_actor_host()
    runtime = OrgFsRuntime(tmp_path / "fast-claim-state", node_id="node-b", author=f"user:{BOB}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    facade = runtime.facade
    space_id = "88888888-8888-4888-8888-888888888888"
    held: dict[str, Any] | None = None
    with _active_turn_guard() as (guard, baseline):
        try:
            held = _seed_pending_join_with_held_work(facade, space_id, monkeypatch)
            space_dir = runtime._spaces_root / space_id
            atomic_json_write(space_dir / JOIN_MARKER, {"spaceId": space_id})
            with facade._lock:
                lane = facade._ensure_abandon_lane_locked()
            original_submit = lane.submit
            waited_once = {"done": False}

            def delayed_return_submit(request: Any) -> AdmissionResult:
                result = original_submit(request)
                if (
                    result is AdmissionResult.ACCEPTED
                    and getattr(request.payload, "space_id", None) == space_id
                    and not waited_once["done"]
                ):
                    waited_once["done"] = True
                    assert request.payload.done.wait(timeout=5.0)
                return result

            monkeypatch.setattr(lane, "submit", delayed_return_submit)

            assert facade.abandon_join(space_id, 0.0) is True
            assert waited_once["done"] is True
            assert space_dir.is_dir()
            with facade._lock:
                pending = facade._pending_abandons[space_id]
                assert pending.done.is_set()
                assert not pending.stopped
                assert not pending.scheduled, (
                    "post-submit scheduled=True overwrite left timed-out handle marked scheduled"
                )

            with pytest.raises(OrgFsError):
                _run_in_actor_turn(
                    host, "org-cell-fast-claim-test", lambda: facade.begin_join(space_id)
                )
            assert space_dir.is_dir()

            held["release_turn"].set()
            held["release_effect"].set()
            for future in held["futures"]:
                with pytest.raises(OrgFsError):
                    future.result(timeout=5.0)

            assert _wait_until(lambda: not space_dir.exists()), (
                "post-submit scheduled=True overwrite permanently wedged abandon recovery"
            )
            assert held["owner"].effects.stopped()
            assert (
                _new_rollback_waits(guard, baseline, any_site_for_actor="org-cell-fast-claim-test")
                == []
            )
        finally:
            if held is not None:
                held["release_turn"].set()
                held["release_effect"].set()
                held["pool"].shutdown(wait=False)
            runtime.close()
            host.shutdown(timeout=5.0)
