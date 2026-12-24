"""Every row of the state table in contract/wire/orgfs-sync.md, for both queries (#1833, O2a)."""

from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
import re
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.composition.node_queries import BLOB_REFUSALS, SYNC_REFUSALS
from mobe.core.edge.adapters.storage.replicated_spaces.sync import space as space_sync
from mobe.core.edge.adapters.storage.replicated_spaces.sync.frames import SyncFailure, SyncReply

from ..runtime_state.support import eventually
from .support import BOB, EVE, KEYS, Held, Serving, background

ABSENT = "11111111-1111-4111-8111-111111111111"
OWNER = "user:owner"
BLOCK = b"the same block in two spaces"


@pytest.fixture
def serving(tmp_path: Path) -> Iterator[Serving]:
    node = Serving(tmp_path, holder_candidates=lambda: ("node-b",), supplier_online=lambda _node: True).bind()
    try:
        yield node
    finally:
        node.close()


def _block(serving: Serving, space: str, body: bytes = BLOCK) -> str:
    return serving.runtime.blobs.put(space, body, reason="ref")


def _served(reply: Any) -> dict[str, bytes]:
    assert isinstance(reply, SyncReply), reply
    return {entry.doc_id: entry.update for entry in reply.entries}


def test_a_member_gets_the_content_of_the_space_it_asked_for(serving: Serving) -> None:
    first = serving.space("first", BOB, text="body of the first")
    second = serving.space("second", BOB, text="body of the second")
    for space, mine, other in ((first, b"body of the first", b"second"), (second, b"body of the second", b"first")):
        document = serving.document(space)
        updates = _served(serving.pull(space, documents=[document]))
        assert set(updates) == {"meta", "tree", document}
        assert mine in updates[document]
        assert not any(other in update for update in updates.values())


def test_a_block_in_two_spaces_goes_only_to_members_of_the_named_space(serving: Serving) -> None:
    mine, other = serving.space("mine", BOB), serving.space("other", EVE)
    digest = _block(serving, mine)
    assert _block(serving, other) == digest
    assert serving.chunk(mine, digest, BOB) == BLOCK
    assert serving.chunk(other, digest, BOB) == "not-a-member"
    assert serving.chunk(other, digest, EVE) == BLOCK
    assert serving.chunk(mine, digest, EVE) == "not-a-member"


def test_a_stranger_gets_nothing(serving: Serving) -> None:
    space = serving.space("team", BOB, text="secret body")
    assert serving.codes(space, _block(serving, space), EVE) == ("not-a-member", "not-a-member")


def test_a_removed_member_gets_only_the_document_that_says_so(serving: Serving) -> None:
    space = serving.space("team", BOB, text="secret body")
    digest, document = _block(serving, space), serving.document(space)
    serving.runtime.facade.remove_member(space, BOB)
    updates = _served(serving.pull(space, documents=[document]))
    assert set(updates) == {"meta"}
    assert b"secret body" not in updates["meta"]
    assert serving.chunk(space, digest) == "not-a-member"


@pytest.mark.parametrize(
    ("author", "listed", "answer"),
    [
        (EVE, True, "not-a-member"),
        (BOB, False, "unknown-blob"),
        ("user:previous", True, "not-a-member"),
        (OWNER, False, "unknown-blob"),
        ("user:visitor", False, "not-a-member"),
    ],
    ids=["first", "second", "third", "fourth", "fifth"],
)
def test_a_block_answer_requires_the_named_space_reference(
    serving: Serving, monkeypatch: pytest.MonkeyPatch, author: str, listed: bool, answer: str,
) -> None:
    space = serving.space("team", BOB, "user:previous")
    serving.runtime.facade.remove_member(space, "user:previous")
    inspected = []

    def referenced(request: dict[str, Any]) -> None:
        assert not listed
        inspected.append(request["spaceId"])

    def unexpected_read(_request: object) -> bytes:
        pytest.fail("a block without a reference should not be read")

    monkeypatch.setattr(serving.runtime.blobs, "get_referenced_chunk", referenced)
    monkeypatch.setattr(serving.runtime.blobs, "get_chunk", unexpected_read)

    def settled() -> object:
        inspected.clear()
        code = serving.chunk(space, "1" * 64, author)
        assert code != "busy"
        return code

    assert eventually(settled) == answer
    assert inspected == ([space, space] if answer == "unknown-blob" else [])


def test_a_space_this_node_never_had_is_unknown(serving: Serving) -> None:
    space = serving.space("team", BOB)
    assert serving.codes(ABSENT, _block(serving, space)) == ("no-holder-online", "unknown-space")


def test_a_space_is_unavailable_while_it_is_purged_and_then_unknown(
    serving: Serving, monkeypatch: pytest.MonkeyPatch,
) -> None:
    space = serving.space("own")
    digest = _block(serving, space)
    assert serving.codes(space, digest, OWNER) == ("served", "served")
    seen: dict[str, Any] = {}
    for step in ("_detach_space", "_delete_space_storage"):
        run = getattr(serving.runtime, step)

        def observed(*args: Any, step: str = step, run: Any = run) -> None:
            seen[f"before {step}"] = serving.codes(space, digest, OWNER)
            run(*args)

        monkeypatch.setattr(serving.runtime, step, observed)
    detach = serving.runtime.facade.detach_space

    def detached(*args: Any, **options: Any) -> bool:
        done = detach(*args, **options)
        seen["facade detached"] = serving.codes(space, digest, OWNER)
        return done

    monkeypatch.setattr(serving.runtime.facade, "detach_space", detached)
    serving.runtime.purge_space(space)
    assert seen == dict.fromkeys(
        ("before _detach_space", "facade detached", "before _delete_space_storage"), ("unavailable", "unavailable"),
    )
    assert serving.codes(space, digest, OWNER) == ("no-holder-online", "unknown-space")


def test_a_space_without_a_sync_is_unavailable(serving: Serving) -> None:
    serving.wire.refuse = lambda key: "/org/fs3/update/" in key
    space = serving.node.create("team")
    assert serving.runtime._bound_sync(space) is None  # noqa: SLF001 - the declaration is refused
    assert serving.codes(space, _block(serving, space)) == ("unavailable", "unavailable")


def test_a_space_is_unavailable_while_it_is_joined(serving: Serving) -> None:
    seen: list[Any] = []

    def holder(key: str, _payload: bytes) -> list[Any]:
        if ABSENT in key:
            seen.append(serving.codes(ABSENT, "0" * 64))
        return []

    serving.wire.on_query = holder
    with pytest.raises(Exception, match="no-holder-online"):
        serving.runtime.join(ABSENT)
    assert seen == [("unavailable", "unavailable")]
    assert serving.codes(ABSENT, "0" * 64) == ("no-holder-online", "unknown-space")


@pytest.mark.parametrize("change", [
    lambda _value: b"{",
    lambda _value: None,
    lambda _value: b"[]",
    lambda value: {**value, "spaceId": 7},
    lambda value: {**value, "spaceId": ["a"]},
    lambda value: {**value, "schemaVersion": 99},
    lambda value: {key: item for key, item in value.items() if key != "requester"},
])
def test_a_malformed_body_is_refused_before_the_space_is_looked_up(serving: Serving, change: Any) -> None:
    requester = {"node": "node-b", "author": BOB}
    bodies = {
        KEYS.orgfs3_sync(ABSENT, "node-a"): {
            "schemaVersion": 3, "type": "sync", "spaceId": ABSENT, "round": "r1", "requester": requester,
            "vectors": {"meta": "AA==", "tree": "AA=="}, "maxBytes": 1 << 20,
        },
        KEYS.orgfs_blob("0" * 64): {
            "schemaVersion": 1, "type": "orgfs-blob", "spaceId": ABSENT, "digest": "0" * 64, "requester": requester,
        },
    }
    for (key, value), kind in zip(bodies.items(), ("sync-error", "orgfs-error")):
        changed = change(value)
        body = json.dumps(changed).encode() if isinstance(changed, dict) else changed
        [frame] = serving.wire.ask(key, body)
        answer = json.loads(frame)
        assert (answer["type"], answer["code"]) == (kind, "invalid-argument")


def test_a_body_that_names_another_space_than_its_key_is_refused(serving: Serving) -> None:
    space = serving.space("team", BOB)
    pulled: dict[str, bytes] = {}
    serving.wire.ask = lambda _key, payload: pulled.setdefault("body", payload) and []  # type: ignore[method-assign]
    serving.pull(space)
    del serving.wire.ask
    for named in (ABSENT, "*", ".."):
        [frame] = serving.wire.ask(f"{KEYS.prefix}/org/fs3/sync/{named}/node-a", pulled["body"])
        assert json.loads(frame)["code"] == "invalid-argument"


@pytest.mark.parametrize("query", ["sync", "block"])
def test_a_third_request_of_a_busy_space_is_refused_and_other_spaces_are_served(
    serving: Serving, monkeypatch: pytest.MonkeyPatch, query: str,
) -> None:
    busy, other = serving.space("busy", BOB), serving.space("other", BOB)
    digest = _block(serving, busy)
    assert _block(serving, other) == digest
    held, owner = Held(), serving.runtime._meshes[busy].host  # noqa: SLF001 - the space that is slow
    name = "read_vectors" if query == "sync" else "get_referenced_chunk"
    target = owner if query == "sync" else serving.runtime.blobs
    ask = (lambda: serving.pull(busy)) if query == "sync" else (lambda: serving.chunk(busy, digest))
    with monkeypatch.context() as patched:
        patched.setattr(target, name, held.wrap(getattr(target, name)))
        with background(ask, ask) as results:
            held.wait_entered(2)
            patched.undo()
            assert serving.codes(busy, digest) == ("busy", "busy")
            assert serving.codes(busy, digest, EVE) == ("not-a-member", "not-a-member")
            assert serving.codes(other, digest) == ("served", "served")
            held.open.set()
    assert not any(isinstance(result, (SyncFailure, BaseException, str)) for result in results), results
    assert serving.codes(busy, digest) == ("served", "served")


def test_one_request_that_takes_too_long_makes_its_space_busy(
    serving: Serving, monkeypatch: pytest.MonkeyPatch,
) -> None:
    space = serving.space("slow", BOB)
    digest, now = _block(serving, space), [100.0]
    monkeypatch.setattr(space_sync, "time", SimpleNamespace(monotonic=lambda: now[0]))
    held, host = Held(), serving.runtime._meshes[space].host  # noqa: SLF001 - the space that is slow
    with monkeypatch.context() as patched:
        patched.setattr(host, "read_vectors", held.wrap(host.read_vectors))
        with background(lambda: serving.pull(space)):
            held.wait_entered()
            patched.undo()
            monkeypatch.setattr(space_sync, "time", SimpleNamespace(monotonic=lambda: now[0]))
            now[0] += 0.5
            assert serving.codes(space, digest) == ("served", "served")
            now[0] += 0.01
            assert serving.codes(space, digest) == ("busy", "busy")
            held.open.set()
    assert serving.codes(space, digest) == ("served", "served")


def test_a_space_replaced_while_it_answers_says_unavailable_and_does_not_hand_over(
    serving: Serving, monkeypatch: pytest.MonkeyPatch,
) -> None:
    space = serving.space("team", BOB, text="old body")
    digest, held, runtime = _block(serving, space), Held(), serving.runtime
    old = runtime._meshes[space]  # noqa: SLF001 - the object that has the request
    with monkeypatch.context() as patched:
        patched.setattr(old.host, "read_vectors", held.wrap(old.host.read_vectors))
        patched.setattr(runtime.blobs, "get_referenced_chunk", held.wrap(runtime.blobs.get_referenced_chunk))
        with background(lambda: serving.pull(space), lambda: serving.chunk(space, digest)) as results:
            held.wait_entered(2)
            patched.undo()
            runtime._meshes[space] = successor = SimpleNamespace(calls=0)  # noqa: SLF001 - the same id again
            held.open.set()
    runtime._meshes[space] = old  # noqa: SLF001
    assert isinstance(results[0], SyncFailure) and results[0].code == "unavailable"
    assert results[1] == "unavailable"
    assert successor.calls == 0


def test_a_purge_waits_for_the_request_in_progress_while_others_are_refused(
    serving: Serving, monkeypatch: pytest.MonkeyPatch,
) -> None:
    space = serving.space("own")
    digest, held, runtime = _block(serving, space), Held(), serving.runtime
    host = runtime._meshes[space].host  # noqa: SLF001 - the space that is slow
    closing = threading.Event()
    close = runtime._meshes[space].close  # noqa: SLF001

    def observed_close(*args: Any, **options: Any) -> None:
        closing.set()
        close(*args, **options)

    monkeypatch.setattr(runtime._meshes[space], "close", observed_close)  # noqa: SLF001
    with monkeypatch.context() as patched:
        patched.setattr(host, "read_vectors", held.wrap(host.read_vectors))
        with background(*[lambda: serving.pull(space, OWNER)] * 2) as answers:
            held.wait_entered(2)
            with background(lambda: runtime.purge_space(space)) as purge:
                assert closing.wait(10)
                assert serving.codes(space, digest, OWNER) == ("unavailable", "unavailable")
                held.open.set()
    assert purge[0]["purged"] is True
    assert [getattr(answer, "code", answer) for answer in answers] == ["unavailable", "unavailable"]
    assert serving.codes(space, digest) == ("no-holder-online", "unknown-space")


def test_the_contract_lists_every_code_that_is_sent() -> None:
    root = Path(__file__).resolve().parents[4]
    text = (root / "contract/wire/orgfs-sync.md").read_text("utf-8")
    listed = {}
    for kind in ("sync-error", "orgfs-error"):
        sentence = text.split(f"The codes of `{kind}` are ")[1].split("\n\n")[0]
        listed[kind] = {code for code in re.findall(r"`([a-z-]+)`", sentence) if "-error" not in code}
    listed["orgfs-error"] -= {"offset", "length"}
    assert listed["sync-error"] == SYNC_REFUSALS
    assert listed["orgfs-error"] == BLOB_REFUSALS


def test_a_failure_inside_an_answer_is_unavailable_and_says_nothing_about_this_device(
    serving: Serving, monkeypatch: pytest.MonkeyPatch,
) -> None:
    space = serving.space("team", BOB)
    digest = _block(serving, space)

    def broken(*_args: Any) -> Any:
        raise OSError("/private/state/orgfs is gone")

    host = serving.runtime._meshes[space].host  # noqa: SLF001
    monkeypatch.setattr(host, "read_vectors", broken)
    monkeypatch.setattr(serving.runtime.blobs, "get_referenced_chunk", broken)
    pulled = serving.pull(space)
    assert isinstance(pulled, SyncFailure) and pulled.code == "unavailable"
    assert "/private" not in pulled.message
    assert serving.chunk(space, digest) == "unavailable"
