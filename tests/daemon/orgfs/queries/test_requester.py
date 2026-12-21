"""What a node makes of the refusals that another node answers (#1833, O2a)."""

from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.network import supplier_health
from mobe.core.edge.adapters.storage.replicated_spaces.storage.blobs import encode_error as encode_blob_error
from mobe.core.edge.adapters.storage.replicated_spaces.sync import SyncError
from mobe.core.edge.adapters.storage.replicated_spaces.sync.frames import encode_error

from .support import Serving, wait_until

ABSENT = "11111111-1111-4111-8111-111111111111"
FAILURES = supplier_health.ORGFS_SUPPLIER_SYNC_FAILURE_THRESHOLD


@pytest.fixture
def asking(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Serving]:
    monkeypatch.setattr(supplier_health, "ORGFS_SYNC_RETRY_BACKOFF_SECONDS", (0.0, 0.0, 0.0))
    node = Serving(
        tmp_path, holder_candidates=lambda: ("node-b", "node-c"), supplier_online=lambda _node: True,
    ).bind()
    node.runtime._node_gate = lambda _space: lambda _node: True  # noqa: SLF001 - every node is a member's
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
