# Decision record (file header; no inline comments by repository rule):
# - Deterministic regressions for off-turn join retry synchronization against
#   pending abandon fence retirement across direct facade retries and the
#   normal OrgFsRuntime.join lifecycle path, without time-based sleep races.
"""Deterministic regressions for OrgFS join retry after off-turn abandon."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
from typing import Any

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.stores import JOIN_MARKER
from mobe.kernel import atomic_json_write, create_actor_host
from tests.daemon.orgfs.authority.test_abandon_join_off_turn import (
    BOB,
    OWNER,
    _active_turn_guard,
    _new_rollback_waits,
    _run_in_actor_turn,
    _seed_pending_join_with_held_work,
)


def test_off_turn_begin_join_waits_for_discard_fence_retirement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = create_actor_host()
    runtime = OrgFsRuntime(tmp_path / "fence-state", node_id="node-b", author=f"user:{BOB}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    facade = runtime.facade
    space_id = "99999999-9999-4999-8999-999999999999"
    discard_dir_removed = threading.Event()
    release_discard = threading.Event()
    retry_saw_fence = threading.Event()
    wait_entered = threading.Event()
    retry_finished = threading.Event()
    with _active_turn_guard() as (guard, baseline):
        try:
            facade.begin_join(space_id)
            facade._ensure_space_state_owner(space_id)
            space_dir = runtime._spaces_root / space_id
            atomic_json_write(space_dir / JOIN_MARKER, {"spaceId": space_id})
            gen_before = facade._space_generations[space_id]
            original_discard = facade._store_discard
            armed_discard = {"once": True}

            def rendezvous_discard(target: str) -> None:
                if original_discard is not None:
                    original_discard(target)
                if target == space_id and armed_discard["once"]:
                    armed_discard["once"] = False
                    discard_dir_removed.set()
                    assert release_discard.wait(timeout=5.0)

            monkeypatch.setattr(facade, "_store_discard", rendezvous_discard)
            assert (
                _run_in_actor_turn(
                    host, "org-cell-fence-test", lambda: facade.abandon_join(space_id, 5.0)
                )
                is True
            )
            assert discard_dir_removed.wait(timeout=5.0)
            assert not space_dir.exists()
            assert facade._has_pending_abandon(space_id)

            with facade._lock:
                pending = facade._pending_abandons[space_id]

            with pytest.raises(OrgFsError) as on_turn:
                _run_in_actor_turn(
                    host, "org-cell-fence-test", lambda: facade.begin_join(space_id)
                )
            assert on_turn.value.code == "unavailable"
            assert (
                _new_rollback_waits(guard, baseline, any_site_for_actor="org-cell-fence-test")
                == []
            )

            original_nudge = facade._nudge_pending_abandon
            nudge_armed = {"active": False}

            def observed_nudge(target: str) -> None:
                if target == space_id and nudge_armed["active"]:
                    nudge_armed["active"] = False
                    retry_saw_fence.set()
                original_nudge(target)

            monkeypatch.setattr(facade, "_nudge_pending_abandon", observed_nudge)

            retired_event = getattr(pending, "retired", None)
            if retired_event is not None:
                original_wait = retired_event.wait

                def observed_wait(timeout: float | None = None) -> bool:
                    wait_entered.set()
                    return original_wait(timeout)

                monkeypatch.setattr(retired_event, "wait", observed_wait)

            early_state: dict[str, object] = {}

            def release_after_fence_observed() -> None:
                assert retry_saw_fence.wait(timeout=5.0)
                if retired_event is not None:
                    assert wait_entered.wait(timeout=5.0)
                early_state["finished_early"] = retry_finished.is_set()
                early_state["dir_recreated_early"] = space_dir.exists()
                early_state["generation_before_release"] = facade._space_generations[space_id]
                release_discard.set()

            with ThreadPoolExecutor(max_workers=1) as releaser:
                release_future = releaser.submit(release_after_fence_observed)
                nudge_armed["active"] = True
                try:
                    facade.begin_join(space_id)
                finally:
                    retry_finished.set()
                    release_discard.set()
                release_future.result(timeout=5.0)

            assert early_state == {
                "finished_early": False,
                "dir_recreated_early": False,
                "generation_before_release": gen_before,
            }
            assert not facade._has_pending_abandon(space_id)
            assert space_dir.is_dir()
            assert facade._space_generations[space_id] == gen_before + 1
            assert facade.abandon_join(space_id) is True
            assert not space_dir.exists()
            assert (
                _new_rollback_waits(guard, baseline, any_site_for_actor="org-cell-fence-test")
                == []
            )
        finally:
            release_discard.set()
            runtime.close()
            host.shutdown(timeout=5.0)


def test_off_turn_retry_handles_timeout_reschedule_concurrency_and_discard_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = create_actor_host()
    owner_rt = OrgFsRuntime(tmp_path / "owner-rt", node_id="node-a", author=f"user:{OWNER}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    member_rt = OrgFsRuntime(tmp_path / "member-rt", node_id="node-b", author=f"user:{BOB}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    facade = member_rt.facade
    created = owner_rt.facade.create_space("rescheduled-join")
    space_id = created.space_id
    owner_rt.facade.invite(space_id, f"user:{BOB}", "rw")
    held: dict[str, Any] | None = None
    discard_dir_removed = threading.Event()
    release_discard = threading.Event()
    concurrent_dir_removed = threading.Event()
    release_concurrent = threading.Event()
    fail_discard_entered = threading.Event()
    release_fail_discard = threading.Event()
    with _active_turn_guard() as (guard, baseline):
        try:
            held = _seed_pending_join_with_held_work(facade, space_id, monkeypatch)
            space_dir = member_rt._spaces_root / space_id
            atomic_json_write(space_dir / JOIN_MARKER, {"spaceId": space_id})
            original_discard = facade._store_discard
            phase = {"mode": "reschedule"}

            def staged_discard(target: str) -> None:
                if target == space_id and phase["mode"] == "fail":
                    fail_discard_entered.set()
                    assert release_fail_discard.wait(timeout=5.0)
                    raise RuntimeError("discard boom")
                if original_discard is not None:
                    original_discard(target)
                if target == space_id and phase["mode"] == "reschedule":
                    phase["mode"] = "pass"
                    discard_dir_removed.set()
                    assert release_discard.wait(timeout=5.0)
                elif target == space_id and phase["mode"] == "concurrent":
                    phase["mode"] = "pass"
                    concurrent_dir_removed.set()
                    assert release_concurrent.wait(timeout=5.0)

            monkeypatch.setattr(facade, "_store_discard", staged_discard)
            assert (
                _run_in_actor_turn(
                    host, "org-cell-retry-edge-test", lambda: facade.abandon_join(space_id, 0.05)
                )
                is True
            )
            with facade._lock:
                pending = facade._pending_abandons[space_id]
            assert pending.done.wait(timeout=5.0)
            assert pending.stopped is False

            held["release_turn"].set()
            held["release_effect"].set()
            for future in held["futures"]:
                with pytest.raises(OrgFsError):
                    future.result(timeout=5.0)

            assert discard_dir_removed.wait(timeout=5.0)
            assert pending.done.is_set()
            assert not space_dir.exists()
            assert facade._has_pending_abandon(space_id)

            wait_entered = threading.Event()
            original_retired_wait = pending.retired.wait

            def observed_retired_wait(timeout: float | None = None) -> bool:
                wait_entered.set()
                return original_retired_wait(timeout)

            monkeypatch.setattr(pending.retired, "wait", observed_retired_wait)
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

            with ThreadPoolExecutor(max_workers=1) as releaser:
                release_future = releaser.submit(
                    lambda: (wait_entered.wait(timeout=5.0), release_discard.set())[0]
                )
                joined = member_rt.join(space_id)
                assert release_future.result(timeout=5.0) is True
            assert joined.space_id == space_id
            assert space_dir.is_dir()
            assert not facade._has_pending_abandon(space_id)

            space_id2 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
            facade.begin_join(space_id2)
            facade._ensure_space_state_owner(space_id2)
            space_dir2 = member_rt._spaces_root / space_id2
            atomic_json_write(space_dir2 / JOIN_MARKER, {"spaceId": space_id2})
            gen2_before = facade._space_generations[space_id2]
            space_id = space_id2
            phase["mode"] = "concurrent"

            assert (
                _run_in_actor_turn(
                    host, "org-cell-retry-edge-test", lambda: facade.abandon_join(space_id2, 5.0)
                )
                is True
            )
            assert concurrent_dir_removed.wait(timeout=5.0)
            with pytest.raises(OrgFsError) as timed_out:
                facade.begin_join(space_id2, abandon_wait_timeout=0.03)
            assert timed_out.value.code == "unavailable"
            assert not space_dir2.exists()

            with facade._lock:
                pending2 = facade._pending_abandons[space_id2]
            wait_lock = threading.Lock()
            wait_count = {"n": 0}
            both_waiting = threading.Event()
            original_wait2 = pending2.retired.wait

            def counted_wait(timeout: float | None = None) -> bool:
                with wait_lock:
                    wait_count["n"] += 1
                    if wait_count["n"] == 2:
                        both_waiting.set()
                return original_wait2(timeout)

            monkeypatch.setattr(pending2.retired, "wait", counted_wait)

            def attempt_begin(explicit_timeout: float | None) -> str:
                try:
                    facade.begin_join(space_id2, abandon_wait_timeout=explicit_timeout)
                    return "ok"
                except OrgFsError as error:
                    return error.code

            with ThreadPoolExecutor(max_workers=2) as pool:
                peer_future = pool.submit(attempt_begin, 5.0)
                release_future = pool.submit(
                    lambda: (both_waiting.wait(timeout=5.0), release_concurrent.set())[0]
                )
                main_outcome = attempt_begin(None)
                outcomes = [main_outcome, peer_future.result(timeout=5.0)]
                assert release_future.result(timeout=5.0) is True
            assert sorted(outcomes) == ["already-exists", "ok"]
            assert facade._space_generations[space_id2] == gen2_before + 1
            assert space_dir2.is_dir()

            facade._ensure_space_state_owner(space_id2)
            phase["mode"] = "fail"
            assert (
                _run_in_actor_turn(
                    host, "org-cell-retry-edge-test", lambda: facade.abandon_join(space_id2, 5.0)
                )
                is True
            )
            assert fail_discard_entered.wait(timeout=5.0)
            with facade._lock:
                pending_fail = facade._pending_abandons[space_id2]
            fail_wait_entered = threading.Event()
            original_fail_wait = pending_fail.retired.wait

            def observed_fail_wait(timeout: float | None = None) -> bool:
                fail_wait_entered.set()
                return original_fail_wait(timeout)

            monkeypatch.setattr(pending_fail.retired, "wait", observed_fail_wait)
            with ThreadPoolExecutor(max_workers=1) as fail_pool:
                fail_release = fail_pool.submit(
                    lambda: (fail_wait_entered.wait(timeout=5.0), release_fail_discard.set())[0]
                )
                with pytest.raises(OrgFsError) as discard_err:
                    facade.begin_join(space_id2)
                assert fail_release.result(timeout=5.0) is True
            assert discard_err.value.code == "unavailable"
            assert not facade._has_pending_abandon(space_id2)
            assert (
                _new_rollback_waits(guard, baseline, any_site_for_actor="org-cell-retry-edge-test")
                == []
            )
        finally:
            release_discard.set()
            release_concurrent.set()
            release_fail_discard.set()
            if held is not None:
                held["release_turn"].set()
                held["release_effect"].set()
                held["pool"].shutdown(wait=False)
            member_rt.close()
            owner_rt.close()
            host.shutdown(timeout=5.0)
