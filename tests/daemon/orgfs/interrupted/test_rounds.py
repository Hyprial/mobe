"""Pulls and block fetches cut by this node's own session replacement (#2144)."""

from __future__ import annotations

import hashlib
import time
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.network import supplier_health
from mobe.core.edge.adapters.storage.replicated_spaces.sync import blobs, pull

from .support import BLOB, LIVELINESS, SYNC, interrupted, wait_until

CHUNK = 768_000
LARGE = "x" * 1_800_000
BLOCK = b"\x00\x01" + b"block" * 4096


@pytest.fixture
def joined(holder: Any, asker: Any) -> tuple[Any, str, Any]:
    """An asking device in one space that is up to date and pulls only when told."""

    space = holder.space("task", "user:bob", text="the task")
    node = asker("node-b")
    assert node.runtime.join(space).space_id == space
    return node, space, node.alone(space)


def _behind_with_a_large_document(holder: Any, sync: Any, space: str) -> None:
    """The asking device knows two new documents; the content of one of them needs three chunks."""

    holder.runtime.facade.write_text(space, "large.md", LARGE)
    holder.runtime.facade.write_text(space, "small.md", "small")
    assert sync.sync_from("node-b") > 0


def test_a_cut_round_asks_the_same_holder_again(holder: Any, joined: Any) -> None:
    node, space, sync = joined
    holder.runtime.facade.mkdir(space, "new")
    accepted = node.cut(SYNC, lambda: sync.sync_from("node-b", timeout=5.0))
    assert isinstance(accepted, int) and accepted > 0, accepted
    assert node.wire.holders_asked() == ["node-b", "node-b"]
    assert node.failures() == (0, 0)


def test_a_round_that_stays_cut_is_no_answer_of_the_holder(joined: Any) -> None:
    node, _space, sync = joined
    assert interrupted(node.cut(SYNC, lambda: sync.sync_from("node-b", timeout=0.05)))
    assert node.wire.holders_asked() == ["node-b"]


def _closing(sync: Any) -> None:
    sync._closed = True  # noqa: SLF001 - what close does first


def test_a_closed_sync_takes_no_pause_and_does_not_ask_again(joined: Any, pauses: list[float]) -> None:
    node, _space, sync = joined
    cut = node.cut(SYNC, lambda: sync.sync_from("node-b", timeout=5.0), before=lambda: _closing(sync))
    assert interrupted(cut)
    assert pauses == []
    assert node.wire.holders_asked() == ["node-b"]


def test_a_sync_closed_during_the_pause_does_not_ask_again(joined: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    node, _space, sync = joined
    clock = SimpleNamespace(monotonic=time.monotonic, sleep=lambda _seconds: _closing(sync))
    monkeypatch.setattr(pull, "time", clock)
    assert interrupted(node.cut(SYNC, lambda: sync.sync_from("node-b", timeout=5.0)))
    assert node.wire.holders_asked() == ["node-b"]


def test_a_cut_round_of_a_closing_sync_is_no_success_of_the_holder(holder: Any, joined: Any) -> None:
    node, space, sync = joined
    _behind_with_a_large_document(holder, sync, space)
    node.runtime._supplier_sync_health.record_failure("node-b", "sync-failed")  # noqa: SLF001

    def pull_once() -> bool:
        admitted = type(sync).schedule_sync_from(sync, "node-b")
        wait_until(sync.idle, 10.0)
        return admitted

    assert node.cut(BLOB, pull_once, before=lambda: _closing(sync)) is True
    assert node.failures() == (1, 0)
    assert node.node.events("orgfs.sync.recovered") == []


@pytest.fixture
def late(joined: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A clock that passes the deadline of a round while the holder answers it, before the first block."""

    node, _space, _sync = joined
    passed = [0.0]
    clock = SimpleNamespace(monotonic=lambda: time.monotonic() + passed[0], sleep=time.sleep)
    for module in (pull, blobs):
        monkeypatch.setattr(module, "time", clock)
    ask = node.wire.on_query

    def answer(key: str, payload: bytes) -> Any:
        if SYNC in key:
            passed[0] += 60.0
        return ask(key, payload)

    node.wire.on_query = answer
    return clock


def test_a_block_cut_after_the_deadline_is_not_asked_again(holder: Any, joined: Any, late: Any) -> None:
    node, space, sync = joined
    _behind_with_a_large_document(holder, sync, space)
    deadline = late.monotonic() + 30.0
    assert interrupted(node.cut(BLOB, lambda: sync.sync_from("node-b", deadline_monotonic=deadline)))
    assert node.wire.offsets_asked() == [0]
    assert sync.sync_from("node-b") > 0
    assert node.text(space, "large.md") == LARGE


def test_a_block_that_is_not_cut_keeps_its_time_after_the_deadline(holder: Any, joined: Any, late: Any) -> None:
    node, space, sync = joined
    _behind_with_a_large_document(holder, sync, space)
    assert sync.sync_from("node-b", deadline_monotonic=late.monotonic() + 30.0) > 0
    assert node.text(space, "large.md") == LARGE


def test_a_cut_block_of_a_page_loses_no_other_entry_and_is_no_success(
    holder: Any, joined: Any, no_time_to_ask_again: None,
) -> None:
    node, space, sync = joined
    _behind_with_a_large_document(holder, sync, space)
    completed = len(node.node.events("orgfs.sync.completed"))
    assert interrupted(node.cut(BLOB, lambda: sync.sync_from("node-b")))
    assert node.text(space, "small.md") == "small"
    with pytest.raises(OrgFsError) as pending:
        node.text(space, "large.md")
    assert pending.value.code == "content-pending"
    assert len(node.node.events("orgfs.sync.completed")) == completed
    assert not sync._sync_rerun  # noqa: SLF001 - what the caller loses: no count and no rerun
    assert [item.node for item in sync.observations()] == ["node-b"]
    assert sync.sync_from("node-b") > 0
    assert node.text(space, "large.md") == LARGE


def test_a_cut_chunk_is_asked_again_at_its_own_place(holder: Any, joined: Any) -> None:
    node, space, sync = joined
    _behind_with_a_large_document(holder, sync, space)
    accepted = node.cut(BLOB, lambda: sync.sync_from("node-b"), skip=1)
    assert isinstance(accepted, int) and accepted > 0, accepted
    assert node.wire.offsets_asked() == [0, CHUNK, CHUNK, 2 * CHUNK]
    assert node.text(space, "large.md") == LARGE


def _block(holder: Any, node: Any, sync: Any, space: str) -> str:
    holder.runtime.facade.write_bytes(space, "data.bin", BLOCK)
    assert sync.sync_from("node-b") > 0
    digest = hashlib.sha256(BLOCK).hexdigest()
    assert not node.runtime.blobs.contains(digest)
    node.wire.asked.clear()
    return digest


@pytest.mark.parametrize("at_the_drain", [False, True], ids=["replaced", "complete-during-the-drain"])
@pytest.mark.parametrize("kind", ["foreground", "background"])
def test_a_cut_block_fetch_asks_again(holder: Any, joined: Any, kind: str, at_the_drain: bool) -> None:
    node, space, sync = joined
    digest = _block(holder, node, sync, space)
    node.wire.ends_at_the_drain = at_the_drain

    def fetch() -> object:
        if kind == "foreground":
            return node.runtime.fetch_blob(space, digest)
        return sync.request_blob(digest).wait(10.0)

    assert node.cut(BLOB, fetch) == (BLOCK if kind == "foreground" else True)
    assert node.runtime.blobs.contains(digest)
    assert node.wire.offsets_asked() == [0, 0]
    assert node.failures() == (0, 0)


def test_a_block_fetch_goes_on_to_the_next_holder_and_can_be_repeated(
    holder: Any, joined: Any, no_time_to_ask_again: None,
) -> None:
    node, space, sync = joined
    digest = _block(holder, node, sync, space)
    error = node.cut(BLOB, lambda: node.runtime.fetch_blob(space, digest))
    assert isinstance(error, OrgFsError), error
    assert (error.code, error.details["reason"]) == ("unavailable", "sync-interrupted")
    node.holders = ("node-b", "node-c")
    assert node.cut(BLOB, lambda: node.runtime.fetch_blob(space, digest)) == BLOCK


def test_the_message_of_an_interrupted_block_fetch_is_that_of_the_interruption(
    holder: Any, joined: Any, no_time_to_ask_again: None,
) -> None:
    """The next holder has no block, which is not why the fetch can be repeated."""

    node, space, sync = joined
    digest = _block(holder, node, sync, space)
    node.holders = ("node-b", "node-c")
    node.wire.on_query = lambda _key, _payload: []
    error = node.cut(BLOB, lambda: node.runtime.fetch_blob(space, digest))
    assert isinstance(error, OrgFsError), error
    assert error.details["reason"] == "sync-interrupted"
    assert "replaced its transport session" in error.message


def test_a_cut_probe_counts_nothing_and_frees_its_place(
    holder: Any, asker: Any, monkeypatch: pytest.MonkeyPatch, no_time_to_ask_again: None,
) -> None:
    monkeypatch.setattr(supplier_health, "ORGFS_SUPPLIER_SYNC_HOLD_BASE_SECONDS", 0.01)
    space = holder.space("task", "user:bob")
    node = asker("node-b")
    node.runtime.join(space)
    sync = node.runtime._mesh(space)  # noqa: SLF001
    wait_until(sync.idle)
    health = node.runtime._supplier_sync_health  # noqa: SLF001
    failures = supplier_health.ORGFS_SUPPLIER_SYNC_FAILURE_THRESHOLD
    for _ in range(failures):
        health.record_failure("node-b", "sync-failed")
    wait_until(lambda: health.hold_remaining("node-b") <= 0)

    def pull() -> bool:
        admitted = sync.schedule_sync_from("node-b")
        wait_until(sync.idle, 10.0)
        return admitted

    assert node.cut(SYNC, pull) is True
    assert node.failures() == (failures, 0)
    assert len(node.node.events("orgfs.sync.interrupted")) == 1
    assert node.node.events("orgfs.sync.failed") == node.node.events("orgfs.sync.recovered") == []
    assert pull() is True
    assert node.failures()[0] < failures


def test_a_refresh_goes_on_to_the_next_holder(holder: Any, joined: Any, no_time_to_ask_again: None) -> None:
    node, space, _sync = joined
    for name in ("node-b", "node-c"):
        node.runtime._apply_announce(name, {"spaces": [{"spaceId": space}]})  # noqa: SLF001
    node.wire.asked.clear()
    holder.runtime.facade.write_text(space, "new.md", "new")
    assert node.cut(SYNC, lambda: node.runtime.refresh_space(space, timeout=5.0)) is False
    assert node.wire.holders_asked() == ["node-b", "node-c"]
    assert "new.md" in {item.path for item in node.runtime.facade.listdir(space, "", recursive=True)}


def test_a_cut_search_keeps_the_known_holders_and_the_other_spaces(holder: Any, asker: Any) -> None:
    node = asker("node-b")
    spaces = [node.space("one"), node.space("two")]
    for space in spaces:
        node.alone(space)
    result = node.cut(LIVELINESS, lambda: node.runtime._maintain_spaces(time.monotonic()))  # noqa: SLF001
    assert result is None
    assert set(node.pulls) == {(space, "node-b") for space in spaces}
