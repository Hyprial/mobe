# Decisions (slice #1550 G3, design gui-polls-and-write-locks §B.5 item 6):
# - The read count is taken on the facade the caller holds: ``read_text`` and
#   ``read_text_snapshot`` are wrapped on the instance, so the count includes
#   the caller's own snapshot read before the change (one per update) and any
#   read-back after the write.
# - The fallback tests use a facade proxy without ``write_text_stored`` (what
#   every fake looks like), a forwarding wrapper that intercepts
#   ``write_text``, a seam replacing ``write_text`` on the instance, a
#   subclass overriding it, a patch of the facade class itself, and a reply
#   whose verification found no match (``_stored_text`` answering None): each
#   must do the real read, and the wrapper, seam or override must see the
#   write.
# - The overrides use ``functools.wraps`` because the space worker runs
#   ``type(facade).write_text.__wrapped__``; each counts caller-side calls.
# - "Process exit after the durable commit, before the reply" is the reply
#   lost after a durable write: the caller sees a failure, the process is
#   reopened, and the retry with the same entry ids finds every key stored and
#   writes nothing.
"""G3: the write reply carries the stored text, verified against the durable store."""

from __future__ import annotations

import functools

import pytest

from mobe.core.domain.messaging.conversations.record import unknown_commit_state
from mobe.core.domain.messaging.conversations.record.blocks import (
    RecordUnavailable,
    block_path,
    update_blocks,
)
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.runtime.ports import StorageError, StoredWrites

CONVERSATION = "c.batchstoredaaaaaaaaaaaaaaaaa"


class _Reads:
    def __init__(self, facade, monkeypatch) -> None:
        self.count = 0
        for name in ("read_text", "read_text_snapshot"):
            real = getattr(facade, name)

            def counted(*args, _real=real, **kwargs):
                self.count += 1
                return _real(*args, **kwargs)

            monkeypatch.setattr(facade, name, counted)


class _NoStoredReply:
    def __init__(self, facade, text_override=None) -> None:
        self._facade = facade
        self._override = text_override

    def __getattr__(self, name):
        if name == "write_text_stored":
            raise AttributeError(name)
        if name == "read_text" and self._override is not None:
            real = self._facade.read_text

            def read(*args, **kwargs):
                text, version = real(*args, **kwargs)
                return self._override(text), version

            return read
        return getattr(self._facade, name)


def _add(key, value):
    def change(values):
        values.setdefault(key, value)

    return change


def test_write_text_stored_answers_the_durable_text(tmp_path, runtime) -> None:
    rt = runtime(tmp_path / "home")
    space = rt.facade.create_space("stored").space_id
    reply = rt.facade.write_text_stored(space, "notes.md", "hello")
    assert reply.text == "hello"
    assert reply.version == rt.facade.read_text(space, "notes.md")[1]


def test_update_blocks_uses_the_stored_reply_and_skips_its_read(tmp_path, runtime, monkeypatch) -> None:
    rt = runtime(tmp_path / "home")
    space = rt.facade.create_space("stored").space_id
    update_blocks(rt.facade, space, CONVERSATION, _add("m1", "one"))
    reads = _Reads(rt.facade, monkeypatch)
    stored = update_blocks(rt.facade, space, CONVERSATION, _add("m2", "two"))
    assert stored == {"m1": "one", "m2": "two"}
    assert reads.count == 1


def test_a_facade_without_stored_replies_reads_back(tmp_path, runtime, monkeypatch) -> None:
    rt = runtime(tmp_path / "home")
    space = rt.facade.create_space("stored").space_id
    update_blocks(rt.facade, space, CONVERSATION, _add("m1", "one"))
    reads = _Reads(rt.facade, monkeypatch)
    stored = update_blocks(_NoStoredReply(rt.facade), space, CONVERSATION, _add("m2", "two"))
    assert stored == {"m1": "one", "m2": "two"}
    assert reads.count == 2


def test_the_read_back_fallback_still_refuses_a_mismatch(tmp_path, runtime) -> None:
    rt = runtime(tmp_path / "home")
    space = rt.facade.create_space("stored").space_id
    update_blocks(rt.facade, space, CONVERSATION, _add("m1", "one"))
    lying = _NoStoredReply(rt.facade, text_override=lambda text: text.replace('"two"', '"forged"'))
    with pytest.raises(RecordUnavailable) as raised:
        update_blocks(lying, space, CONVERSATION, _add("m2", "two"))
    assert unknown_commit_state(raised.value) == "saved"
    assert str(raised.value.__cause__) == "block-read-back-mismatch"


def test_an_unverified_reply_falls_back_to_a_real_read(tmp_path, runtime, monkeypatch) -> None:
    rt = runtime(tmp_path / "home")
    space = rt.facade.create_space("stored").space_id
    update_blocks(rt.facade, space, CONVERSATION, _add("m1", "one"))
    monkeypatch.setattr(rt.facade, "_stored_text", lambda registry, doc_id: None)
    reads = _Reads(rt.facade, monkeypatch)
    stored = update_blocks(rt.facade, space, CONVERSATION, _add("m2", "two"))
    assert stored == {"m1": "one", "m2": "two"}
    assert reads.count == 2


def test_a_reply_lost_after_the_durable_commit_retries_without_rewriting(
    tmp_path, runtime, monkeypatch,
) -> None:
    rt = runtime(tmp_path / "home")
    space = rt.facade.create_space("stored").space_id
    update_blocks(rt.facade, space, CONVERSATION, _add("m1", "one"))
    real = rt.facade.write_text_stored

    def lost(*args, **kwargs):
        real(*args, **kwargs)
        raise OrgFsError("unavailable", {"message": "process exited before the reply"})

    monkeypatch.setattr(rt.facade, "write_text_stored", lost)
    with pytest.raises(Exception):
        update_blocks(rt.facade, space, CONVERSATION, _add("m2", "two"), retry=False)
    rt.close()
    reopened = runtime(tmp_path / "home")
    writes = []
    real_reopened = reopened.facade.write_text_stored
    monkeypatch.setattr(
        reopened.facade, "write_text_stored",
        lambda *a, **k: writes.append(a) or real_reopened(*a, **k),
    )
    stored = update_blocks(reopened.facade, space, CONVERSATION, _add("m2", "two"))
    assert stored == {"m1": "one", "m2": "two"}
    assert writes == []
    assert reopened.facade.read_text(space, block_path(CONVERSATION))[0].count('"two"') == 1


class _Forwarding:
    """A wrapper that intercepts ``write_text`` and forwards everything else."""

    def __init__(self, facade) -> None:
        self._facade = facade
        self.writes = 0

    def write_text(self, *args, **kwargs):
        self.writes += 1
        return self._facade.write_text(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._facade, name)


def test_a_forwarding_wrapper_is_never_bypassed_and_reads_back(tmp_path, runtime, monkeypatch) -> None:
    rt = runtime(tmp_path / "home")
    space = rt.facade.create_space("stored").space_id
    update_blocks(rt.facade, space, CONVERSATION, _add("m1", "one"))
    wrapper = _Forwarding(rt.facade)
    reads = _Reads(rt.facade, monkeypatch)
    stored = update_blocks(wrapper, space, CONVERSATION, _add("m2", "two"))
    assert stored == {"m1": "one", "m2": "two"}
    assert wrapper.writes == 1
    assert reads.count == 2


def test_a_seam_replacing_write_text_is_never_bypassed_and_reads_back(
    tmp_path, runtime, monkeypatch,
) -> None:
    rt = runtime(tmp_path / "home")
    space = rt.facade.create_space("stored").space_id
    update_blocks(rt.facade, space, CONVERSATION, _add("m1", "one"))
    seen = []
    real = rt.facade.write_text
    monkeypatch.setattr(rt.facade, "write_text", lambda *a, **k: seen.append(a) or real(*a, **k))
    reads = _Reads(rt.facade, monkeypatch)
    stored = update_blocks(rt.facade, space, CONVERSATION, _add("m2", "two"))
    assert stored == {"m1": "one", "m2": "two"}
    assert len(seen) == 1
    assert reads.count == 2


def _counting_override(base, seen):
    @functools.wraps(base)
    def write_text(self, *args, **kwargs):
        seen.append(args)
        return base(self, *args, **kwargs)

    return write_text


@pytest.mark.parametrize("override", ["subclass", "class-patch"])
def test_a_class_level_write_text_override_is_never_bypassed_and_reads_back(
    tmp_path, runtime, monkeypatch, override,
) -> None:
    rt = runtime(tmp_path / "home")
    space = rt.facade.create_space("stored").space_id
    update_blocks(rt.facade, space, CONVERSATION, _add("m1", "one"))
    seen = []
    facade_class = type(rt.facade)
    replacement = _counting_override(facade_class.write_text, seen)
    if override == "subclass":
        rt.facade.__class__ = type("Overriding", (facade_class,), {"write_text": replacement})
    else:
        monkeypatch.setattr(facade_class, "write_text", replacement)
    reads = _Reads(rt.facade, monkeypatch)
    stored = update_blocks(rt.facade, space, CONVERSATION, _add("m2", "two"))
    assert stored == {"m1": "one", "m2": "two"}
    assert len(seen) == 1
    assert reads.count == 2


def test_only_an_unmodified_facade_advertises_stored_writes(tmp_path, runtime, monkeypatch) -> None:
    rt = runtime(tmp_path / "home")
    assert isinstance(rt.facade, StoredWrites)
    assert rt.facade.stored_writes_available()
    assert not isinstance(_Forwarding(rt.facade), StoredWrites)
    monkeypatch.setattr(rt.facade, "write_text", lambda *a, **k: None)
    assert not rt.facade.stored_writes_available()


@pytest.mark.parametrize("failure", [
    StorageError("unavailable"), StorageError("resource-exhausted"), StorageError("stale-write"), OSError("disk"),
], ids=str)
def test_a_failed_read_after_the_save_never_runs_the_change_again(tmp_path, runtime, failure) -> None:
    facade = runtime(tmp_path / "home").facade
    space = facade.create_space("stored").space_id

    def refuse(_text):
        raise failure

    def increment(values):
        values["n"] = str(int(values.get("n", "0")) + 1)

    with pytest.raises(RecordUnavailable) as raised:
        update_blocks(_NoStoredReply(facade, text_override=refuse), space, CONVERSATION, increment)
    assert unknown_commit_state(raised.value) == "saved"
    assert update_blocks(facade, space, CONVERSATION, lambda values: None) == {"n": "1"}


def test_a_stored_text_that_cannot_be_decoded_is_a_saved_write(tmp_path, runtime, monkeypatch) -> None:
    facade = runtime(tmp_path / "home").facade
    space = facade.create_space("stored").space_id
    monkeypatch.setattr(type(facade), "_stored_text", lambda *_args: "[]")
    with pytest.raises(RecordUnavailable) as raised:
        update_blocks(facade, space, CONVERSATION, _add("m1", "one"))
    assert unknown_commit_state(raised.value) == "saved"
