"""What a node makes of the refusals that another node answers (#1833, O2a)."""

from __future__ import annotations

from collections.abc import Iterator
import threading
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.network import supplier_health
from mobe.core.edge.adapters.storage.replicated_spaces.storage.blobs import encode_error as encode_blob_error
from mobe.core.edge.adapters.storage.replicated_spaces.sync import SyncError
from mobe.core.edge.adapters.storage.replicated_spaces.sync.frames import encode_error
from mobe.core.runtime.ports.transport.presence import ActorOnlineTransition

from ..binding.support import seed
from .support import KEYS, Serving, background, wait_until

ABSENT = "11111111-1111-4111-8111-111111111111"
SPACES = 12
FAILURES = supplier_health.ORGFS_SUPPLIER_SYNC_FAILURE_THRESHOLD


@pytest.fixture
def asking(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Serving]:
    monkeypatch.setattr(supplier_health, "ORGFS_SYNC_RETRY_BACKOFF_SECONDS", (0.0, 0.0, 0.0))
    node = Serving(
        tmp_path, holder_candidates=lambda: ("node-b", "node-c"), supplier_online=lambda _node: True,
    ).bind()
    node.runtime._node_gate_refusal = lambda _space: lambda _node: None  # noqa: SLF001 - every node is a member's
    try:
        yield node
    finally:
        node.close()


def _refuse(code: str, asked: list[str]) -> Any:
    def holder(key: str, payload: bytes) -> list[Any]:
        request = json.loads(payload)
        supplier = key.rsplit("/", 1)[-1]
        asked.append(supplier)
        return [SimpleNamespace(key=key, payload=encode_error(
            space_id=request["spaceId"], round=request["round"], supplier=supplier, code=code, message=code,
        ))]

    return holder


def _pull_until_settled(asking: Serving, space: str) -> None:
    sync = asking.runtime._meshes[space]  # noqa: SLF001
    for _ in range(FAILURES + 1):
        sync.schedule_sync_from("node-b")
        wait_until(sync.idle)


@pytest.mark.parametrize("code", ["busy", "unavailable", "no-holder-online"])
def test_a_refusal_holds_back_its_own_space_only(asking: Serving, code: str) -> None:
    refused, other = asking.space("refused"), asking.space("other")
    asked: list[str] = []
    asking.wire.on_query = _refuse(code, asked)
    _pull_until_settled(asking, refused)
    assert len(asked) >= FAILURES
    assert asking.runtime._supplier_sync_health.failure_count("node-b") == 0  # noqa: SLF001
    assert asking.runtime._meshes[other].schedule_sync_from("node-b") is True  # noqa: SLF001


def test_a_node_that_never_holds_a_space_is_asked_less_and_less(asking: Serving) -> None:
    space = asking.space("team")
    asked: list[str] = []
    asking.wire.on_query = _refuse("no-holder-online", asked)
    _pull_until_settled(asking, space)
    before, sync = len(asked), asking.runtime._meshes[space]  # noqa: SLF001
    for _ in range(50):
        assert sync.schedule_sync_from("node-b") is False
    assert len(asked) == before
    assert sync._supplier_sync_local_health.hold_remaining("node-b") > 0  # noqa: SLF001


@pytest.mark.parametrize("known_holder", [False, True])
def test_an_announce_that_lists_the_space_ends_its_pause(asking: Serving, known_holder: bool) -> None:
    space, other = asking.space("team"), asking.space("other")
    runtime = asking.runtime
    if known_holder:
        runtime._apply_announce("node-b", {"spaces": [{"spaceId": space}]})  # noqa: SLF001
    asking.wire.on_query = _refuse("no-holder-online", [])
    _pull_until_settled(asking, space)
    sync = runtime._meshes[space]  # noqa: SLF001
    runtime._apply_announce("node-b", {"spaces": [{"spaceId": other}]})  # noqa: SLF001
    assert sync.schedule_sync_from("node-b") is False
    runtime._apply_announce("node-b", {"spaces": [{"spaceId": space}]})  # noqa: SLF001
    assert sync.schedule_sync_from("node-b") is True


def test_an_announce_does_not_end_a_pause_for_another_reason(asking: Serving) -> None:
    space = asking.space("team")
    asking.wire.on_query = _refuse("unavailable", [])
    _pull_until_settled(asking, space)
    asking.runtime._apply_announce("node-b", {"spaces": [{"spaceId": space}]})  # noqa: SLF001
    assert asking.runtime._meshes[space].schedule_sync_from("node-b") is False  # noqa: SLF001


@pytest.mark.parametrize("change", [{"supplier": "node-c"}, {"round": "another"}, {"spaceId": ABSENT}, None])
def test_only_a_valid_answer_of_the_asked_node_says_that_it_lacks_the_space(asking: Serving, change: Any) -> None:
    space = asking.space("team")
    valid = _refuse("no-holder-online", [])

    def other(key: str, payload: bytes) -> list[Any]:
        [frame] = valid(key, payload)
        body = b"no frame" if change is None else json.dumps({**json.loads(frame.payload), **change}).encode()
        return [SimpleNamespace(key=key, payload=body)]

    asking.wire.on_query = other
    sync = asking.runtime._meshes[space]  # noqa: SLF001
    with pytest.raises(SyncError) as refused:
        sync.sync_from("node-b")
    assert (refused.value.code, refused.value.details["reason"]) == ("invalid-argument", "invalid-reply")
    asking.wire.on_query = valid
    with pytest.raises(SyncError) as refused:
        sync.sync_from("node-b")
    assert (refused.value.code, refused.value.details["reason"]) == ("unknown-space", "no-holder-online")


def test_a_restart_reaches_the_only_shared_space_of_twelve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The other node holds only the space that is asked last, and says so for each of the others."""

    monkeypatch.setattr(supplier_health, "ORGFS_SYNC_RETRY_BACKOFF_SECONDS", (0.0,))
    shared = max(seed(tmp_path.resolve(), SPACES))
    came_online: list[Any] = []

    def observe(callback: Any) -> Any:
        came_online.append(callback)
        return lambda: None

    node = Serving(
        tmp_path, observe_supplier_online=observe, supplier_online=lambda _node: True,
        holder_candidates=lambda: ("node-b",),
    )
    asked: list[str] = []
    refuse = _refuse("no-holder-online", [])

    def holder(key: str, payload: bytes) -> list[Any]:
        space = json.loads(payload)["spaceId"]
        asked.append(space)
        if space != shared:
            return refuse(key, payload)
        [body] = node.wire.ask(KEYS.orgfs3_sync(space, "node-a"), payload)
        answer = json.dumps({**json.loads(body), "supplier": "node-b"}).encode()
        return [SimpleNamespace(key=key, payload=answer)]

    node.wire.on_query = holder
    try:
        runtime = node.runtime
        runtime._node_gate_refusal = lambda _space: lambda _node: None  # noqa: SLF001 - every node is a member's
        node.bind()
        assert runtime.stores.snapshot_ids()[-1] == shared
        came_online[0](ActorOnlineTransition(generation=1, actor="node-b"))
        wait_until(lambda: any(item.node == "node-b" for item in runtime._meshes[shared].observations()))  # noqa: SLF001
        wait_until(lambda: len(set(asked)) == SPACES and all(sync.idle() for sync in runtime._meshes.values()))  # noqa: SLF001
        assert runtime._supplier_sync_health.failure_count("node-b") == 0  # noqa: SLF001
    finally:
        node.close()


def test_silence_holds_back_every_space(asking: Serving) -> None:
    silent, other = asking.space("silent"), asking.space("other")
    _pull_until_settled(asking, silent)
    assert asking.runtime._supplier_sync_health.failure_count("node-b") >= FAILURES  # noqa: SLF001
    assert asking.runtime._meshes[other].schedule_sync_from("node-b") is False  # noqa: SLF001


@pytest.mark.parametrize("code", ["busy", "unavailable"])
def test_a_block_comes_from_the_node_that_serves_it_while_another_refuses(asking: Serving, code: str) -> None:
    space = asking.space("team")
    body = b"block"
    digest = asking.runtime.blobs.put(space, body, reason="ref")
    refusal = SimpleNamespace(key="", payload=encode_blob_error(code, code, {}))

    def holders(key: str, payload: bytes) -> list[Any]:
        [chunk] = asking.wire.ask(key, payload)
        return [refusal, SimpleNamespace(key=key, payload=chunk)]

    sync = asking.runtime._meshes[space]  # noqa: SLF001
    asking.wire.on_query = holders
    assert sync.fetch_blob("node-b", digest) == body
    asking.wire.on_query = lambda _key, _payload: [refusal, refusal]
    with pytest.raises(SyncError) as refused:
        sync.fetch_blob("node-b", digest)
    assert refused.value.code == code


def _answers(*codes: str) -> Any:
    """Refuse with each code in turn, then with the last one forever."""

    queue = list(codes)

    def holder(key: str, payload: bytes) -> list[Any]:
        code = queue.pop(0) if len(queue) > 1 else queue[0]
        return _refuse(code, [])(key, payload)

    return holder


def _held(asking: Serving, space: str) -> bool:
    return asking.runtime._meshes[space].schedule_sync_from("node-b") is False  # noqa: SLF001


def test_an_old_absence_does_not_end_a_later_pause_for_busy(asking: Serving) -> None:
    space = asking.space("team")
    sync = asking.runtime._meshes[space]  # noqa: SLF001
    asking.wire.on_query = _answers("no-holder-online")
    with pytest.raises(SyncError):
        sync.sync_from("node-b")
    assert sync._supplier_sync_local_health.failure_count("node-b") == 0  # noqa: SLF001
    asking.wire.on_query = _answers("busy")
    _pull_until_settled(asking, space)
    assert _held(asking, space)
    asking.runtime._apply_announce("node-b", {"spaces": [{"spaceId": space}]})  # noqa: SLF001
    assert _held(asking, space)
    assert sync._supplier_sync_local_health.failure_count("node-b") >= FAILURES  # noqa: SLF001


@pytest.mark.parametrize("later", ["busy", "unavailable"])
def test_a_pause_that_began_with_absence_but_now_has_another_cause_stays(asking: Serving, later: str) -> None:
    space = asking.space("team")
    asking.wire.on_query = _answers("no-holder-online", later)
    _pull_until_settled(asking, space)
    assert _held(asking, space)
    asking.runtime._apply_announce("node-b", {"spaces": [{"spaceId": space}]})  # noqa: SLF001
    assert _held(asking, space)


def _announce(asking: Serving, space: str) -> None:
    asking.runtime._apply_announce("node-b", {"spaces": [{"spaceId": space}]})  # noqa: SLF001


@pytest.mark.parametrize(("first", "rest"), [
    ("direct", "busy"), ("no-holder-online", "no-holder-online"), ("busy", "busy"),
    ("no-holder-online", "busy"), ("no-holder-online", "unavailable"),
])
def test_an_announce_ends_a_pause_only_while_absence_is_its_cause(asking: Serving, first: str, rest: str) -> None:
    space = asking.space("team")
    sync = asking.runtime._meshes[space]  # noqa: SLF001
    seen: list[str] = []
    if first == "direct":
        asking.wire.on_query = _refuse("no-holder-online", [])
        with pytest.raises(SyncError):
            sync.sync_from("node-b")
    asking.wire.on_query = lambda key, payload: _refuse(rest if seen or first == "direct" else first, seen)(key, payload)
    _pull_until_settled(asking, space)
    assert _held(asking, space)
    _announce(asking, space)
    assert _held(asking, space) is (rest != "no-holder-online")
    wait_until(sync.idle)


def test_an_announce_while_the_absence_that_starts_a_pause_is_recorded_ends_it(
    asking: Serving, monkeypatch: pytest.MonkeyPatch,
) -> None:
    space = asking.space("team")
    sync = asking.runtime._meshes[space]  # noqa: SLF001
    health = sync._supplier_sync_local_health  # noqa: SLF001
    held, release = threading.Event(), threading.Event()
    record = health.record_failure_detail

    def recording(*args: Any, **kwargs: Any) -> Any:
        outcome = record(*args, **kwargs)
        if outcome.hold_started:
            held.set()
            assert release.wait(5)
        return outcome

    monkeypatch.setattr(health, "record_failure_detail", recording)
    asking.wire.on_query = _refuse("no-holder-online", [])
    try:
        assert sync.schedule_sync_from("node-b")
        assert held.wait(5) and health.hold_remaining("node-b") > 0
        _announce(asking, space)
    finally:
        release.set()
    wait_until(sync.idle)
    assert health.hold_remaining("node-b") == 0 and health.failure_count("node-b") == 0


def test_an_announce_after_a_busy_answer_was_counted_keeps_its_pause(asking: Serving) -> None:
    space = asking.space("team")
    sync = asking.runtime._meshes[space]  # noqa: SLF001
    health = sync._supplier_sync_local_health  # noqa: SLF001
    asking.wire.on_query = _answers("no-holder-online", "no-holder-online", "busy")
    assert sync.schedule_sync_from("node-b")
    wait_until(lambda: health.failure_count("node-b") == FAILURES)
    wait_until(sync.idle)
    with background(lambda: _announce(asking, space)) as announced:
        pass
    assert announced == [None], announced
    assert health.failure_count("node-b") == FAILURES and health.hold_remaining("node-b") > 0


def test_an_announce_before_a_busy_answer_is_counted_clears_only_the_absence(asking: Serving) -> None:
    space = asking.space("team")
    sync = asking.runtime._meshes[space]  # noqa: SLF001
    health = sync._supplier_sync_local_health  # noqa: SLF001
    answering, release = threading.Event(), threading.Event()
    seen: list[str] = []

    def reply(key: str, payload: bytes) -> Any:
        if len(seen) == 2:
            answering.set()
            assert release.wait(5)
        return _refuse("no-holder-online" if len(seen) < 2 else "busy", seen)(key, payload)

    asking.wire.on_query = reply
    try:
        assert sync.schedule_sync_from("node-b")
        assert answering.wait(5) and health.failure_count("node-b") == 2
        with background(lambda: _announce(asking, space)) as announced:
            pass
        assert announced == [None], announced
        assert health.failure_count("node-b") == 0
    finally:
        release.set()
    wait_until(sync.idle)
    busy = len(seen) - 2
    assert busy >= 1 and health.failure_count("node-b") == busy, (seen, health.failure_count("node-b"))
    assert (health.hold_remaining("node-b") > 0) is (busy >= FAILURES)
