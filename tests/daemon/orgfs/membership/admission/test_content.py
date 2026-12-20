"""Content rows of the §3.6 table (C7 §5.3 item 2, review must-change 5)."""

from __future__ import annotations

import base64
import json

import pytest
from pycrdt import Array, Map, Text

from mobe.core.edge.adapters.storage.replicated_spaces.membership import (
    ORGFS_TEXT_MAX,
    Accepted,
    Pending,
    Rejected,
    ResultStateAdmission,
)
from tests.daemon.orgfs.membership.support import (
    OWNER,
    Frame,
    Replica,
    deliver,
    forge_content,
    forge_text_delete,
    forge_update,
)

ALICE = "user:alice"
BOB = "user:bob"
DEVICE = "directory/devices/alice/laptop.json"
LEAVE = "directory/leaves/alice.json"


@pytest.fixture
def admission() -> ResultStateAdmission:
    return ResultStateAdmission()


@pytest.fixture
def origin() -> Replica:
    replica = Replica.create(members={ALICE: "rw", BOB: "rw"})
    replica.makedirs("directory/devices", author=OWNER)
    replica.makedirs("directory/leaves", author=OWNER)
    replica.makedirs("directory/devices/alice", author=ALICE)
    replica.write_text(DEVICE, '{"deviceId":"laptop"}', author=ALICE)
    replica.write_text(LEAVE, '{"user":"alice"}', author=ALICE)
    replica.makedirs("notes", author=BOB)
    replica.write_text("notes/a.md", "hello", author=BOB)
    return replica


def _doc_id(replica: Replica, path: str) -> str:
    return str(replica.tree_value().rows[replica.resolve(path)]["doc_id"])


def _rejected(result: object, code: str) -> None:
    assert isinstance(result, Rejected), result
    assert result.code == code, result


def test_path_owner_edits_protected_content(admission, origin) -> None:
    receiver = origin.clone(90)
    content = origin.write_text(DEVICE, '{"deviceId":"laptop-2"}', author=ALICE)[1]
    assert deliver(admission, receiver, content) == Accepted()


def test_other_member_edit_of_protected_content_is_rejected(admission, origin) -> None:
    receiver = origin.clone(90)
    bob = origin.clone(3)
    content = bob.write_text(LEAVE, '{"user":"alice","forged":true}', author=BOB)[1]
    _rejected(deliver(admission, receiver, content), "protected-path")
    assert receiver.staged(content.doc_id).materialize().text == '{"user":"alice"}'


def test_owner_edit_of_a_device_record_is_rejected(admission, origin) -> None:
    receiver = origin.clone(90)
    owner = origin.clone(5)
    _rejected(deliver(admission, receiver, owner.write_text(DEVICE, "{}", author=OWNER)[1]), "protected-path")


def test_any_member_edits_ordinary_content(admission, origin) -> None:
    receiver = origin.clone(90)
    alice = origin.clone(2)
    assert deliver(admission, receiver, alice.write_text("notes/a.md", "by alice", author=ALICE)[1]) == Accepted()
    assert receiver.staged(_doc_id(origin, "notes/a.md")).materialize().authors == {ALICE, BOB}


def test_authors_must_not_shrink(admission, origin) -> None:
    receiver = origin.clone(90)
    doc_id = _doc_id(origin, "notes/a.md")

    def replace_authors(doc, author) -> None:
        authors = doc.get("__orgfs_authors__", type=Map)
        del authors[BOB]
        authors[ALICE] = True
        doc.get("__orgfs__", type=Map)["c"] = 9

    frame = forge_update(doc_id, replace_authors, author=ALICE, client_id=2, base=origin.state(doc_id))
    _rejected(deliver(admission, receiver, frame), "protected-path")


def test_malformed_authors_are_rejected(admission, origin) -> None:
    receiver = origin.clone(90)
    doc_id = _doc_id(origin, "notes/a.md")

    def break_authors(doc, author) -> None:
        doc.get("__orgfs_authors__", type=Map)[ALICE] = "yes"
        doc.get("__orgfs__", type=Map)["c"] = 9

    frame = forge_update(doc_id, break_authors, author=ALICE, client_id=2, base=origin.state(doc_id))
    _rejected(deliver(admission, receiver, frame), "invalid-argument")


def test_pure_delete_text_change_that_does_not_advance_the_vector_is_rejected(admission, origin) -> None:
    receiver = origin.clone(90)
    doc_id = _doc_id(origin, "notes/a.md")
    frame = forge_text_delete(doc_id, origin.state(doc_id), 0, 2, client_id=3)
    _rejected(deliver(admission, receiver, frame), "invalid-argument")
    assert receiver.staged(doc_id).materialize().text == "hello"


def test_insert_without_clock_still_advances_and_is_accepted(admission, origin) -> None:
    receiver = origin.clone(90)
    doc_id = _doc_id(origin, "notes/a.md")
    frame = forge_content(doc_id, origin.state(doc_id), "silent", author=BOB, clock=False, client_id=3)
    assert deliver(admission, receiver, frame) == Accepted()


def test_honest_pure_delete_edit_is_accepted(admission, origin) -> None:
    receiver = origin.clone(90)
    alice = origin.clone(2)
    content = alice.write_text("notes/a.md", "hel", author=ALICE)[1]
    assert deliver(admission, receiver, content) == Accepted()
    assert receiver.staged(content.doc_id).materialize().text == "hel"


def test_design_gap_text_change_without_new_author_is_accepted(admission, origin) -> None:
    receiver = origin.clone(90)
    doc_id = _doc_id(origin, LEAVE)
    frame = forge_content(doc_id, origin.state(doc_id), "forged", author=None, clock=True, client_id=3)
    assert deliver(admission, receiver, frame) == Accepted()


def test_text_over_limit_is_rejected_too_large(admission, origin) -> None:
    receiver = origin.clone(90)
    doc_id = _doc_id(origin, "notes/a.md")
    big = "x" * (ORGFS_TEXT_MAX + 1)
    frame = forge_content(doc_id, origin.state(doc_id), big, author=BOB, clock=True, client_id=3)
    _rejected(deliver(admission, receiver, frame), "too-large")


def test_undecodable_update_is_rejected_invalid_argument(admission, origin) -> None:
    receiver = origin.clone(90)
    doc_id = _doc_id(origin, "notes/a.md")
    _rejected(deliver(admission, receiver, Frame(doc_id, b"\x05garbage", b"")), "invalid-argument")
    for doc in ("meta", "tree"):
        _rejected(deliver(admission, receiver, Frame(doc, b"\x05garbage", b"")), "invalid-argument")


def test_content_before_its_tree_row_is_pending_unknown_doc(admission, origin) -> None:
    receiver = origin.clone(90)
    alice = origin.clone(2)
    tree, content = alice.write_text("notes/new.md", "fresh", author=ALICE)
    assert deliver(admission, receiver, content) == Pending("unknown-doc")
    assert content.doc_id not in receiver.docs
    assert deliver(admission, receiver, tree) == Accepted()
    assert deliver(admission, receiver, content) == Accepted()


@pytest.mark.parametrize("content_first", [True, False])
def test_protected_verdict_does_not_depend_on_arrival_order(admission, origin, content_first) -> None:
    receiver = origin.clone(90)
    bob = origin.clone(3)
    tree, content = bob.write_text("directory/devices/alice/evil.json", "{}", author=BOB)
    if content_first:
        assert deliver(admission, receiver, content) == Pending("unknown-doc")
    _rejected(deliver(admission, receiver, tree), "protected-path")
    assert deliver(admission, receiver, content) == Pending("unknown-doc")
    honest_tree, honest_content = origin.clone(2).write_text(
        "directory/devices/alice/evil.json", "{}", author=ALICE
    )
    assert deliver(admission, receiver, honest_tree) == Accepted()
    _rejected(deliver(admission, receiver, content), "protected-path")


def test_text_limit_equals_the_facade_limit() -> None:
    from mobe.core.edge.adapters.storage.replicated_spaces.document.model import ORGFS_TEXT_MAX as FACADE_LIMIT

    assert ORGFS_TEXT_MAX == FACADE_LIMIT


def test_protected_content_rejection_names_the_path_not_the_doc_id(admission, origin) -> None:
    receiver = origin.clone(90)
    doc_id = _doc_id(origin, DEVICE)
    frame = forge_content(doc_id, origin.state(doc_id), "{}", author=BOB, clock=True, client_id=3)
    result = deliver(admission, receiver, frame)
    _rejected(result, "protected-path")
    assert result.detail["path"] == DEVICE
    assert result.detail["docId"] == doc_id


def _write_blocks(replica: Replica, path: str, blocks: dict[str, str], *, author: str) -> list[Frame]:
    from mobe.core.edge.adapters.storage.replicated_spaces.document import blocks as block_map
    from mobe.core.edge.adapters.storage.replicated_spaces.membership.authorship import local_commit

    node_id = replica.resolve(path)
    if node_id is None:
        parent, name = replica._parent(path)
        node_id, doc_id = replica._new_ids(path, "doc")
        row = {
            "node_id": node_id, "parent": parent, "name": name,
            "kind": "doc", "doc_id": doc_id, "blob_hash": None, "deleted": False,
        }
    else:
        row = dict(replica.tree_value().rows[node_id])
        doc_id = str(row["doc_id"])

    payload = block_map.encode(blocks)

    def edit(doc) -> None:
        with local_commit(doc, "content", author):
            block_map.replace_blocks(doc, payload)

    content = replica._edit(str(doc_id), edit)
    row["contentFrontier"] = base64.b64encode(content.vector).decode("ascii")
    row["deleted"] = False
    return [replica._row_edit({node_id: row}, author), content]


def test_large_block_map_remote_admission_and_multi_replica_merge(admission, origin) -> None:
    chunk = "m" * 1_600_000
    base_blocks = {"b1": chunk, "b2": chunk}
    tree_f, content_f = _write_blocks(origin, "notes/blocks.json", base_blocks, author=ALICE)
    doc_id = content_f.doc_id

    receiver = origin.clone(90)
    left = origin.clone(2)
    right = origin.clone(3)

    left_blocks = {**base_blocks, "b3": chunk}
    right_blocks = {**base_blocks, "b4": chunk}
    assert len(json.dumps(left_blocks).encode("utf-8")) > ORGFS_TEXT_MAX

    left_tree, left_content = _write_blocks(left, "notes/blocks.json", left_blocks, author=ALICE)
    right_tree, right_content = _write_blocks(right, "notes/blocks.json", right_blocks, author=BOB)

    assert deliver(admission, receiver, left_content) == Accepted()
    assert deliver(admission, receiver, left_tree) == Accepted()
    assert deliver(admission, receiver, right_content) == Accepted()
    assert deliver(admission, receiver, right_tree) == Accepted()

    merged = json.loads(receiver.staged(doc_id).materialize().text)
    assert merged == {**base_blocks, "b3": chunk, "b4": chunk}
    assert len(receiver.staged(doc_id).materialize().text.encode("utf-8")) > ORGFS_TEXT_MAX

    assert deliver(admission, left, right_content) == Accepted()
    assert deliver(admission, right, left_content) == Accepted()
    assert left.staged(doc_id).materialize().text == right.staged(doc_id).materialize().text == receiver.staged(doc_id).materialize().text

    updated = {**merged, "b1": "edited"}
    edit_tree, edit_content = _write_blocks(left, "notes/blocks.json", updated, author=ALICE)
    assert deliver(admission, receiver, edit_content) == Accepted()
    assert deliver(admission, receiver, edit_tree) == Accepted()
    assert json.loads(receiver.staged(doc_id).materialize().text)["b1"] == "edited"


def test_block_map_remote_admission_rejects_oversized_and_malformed_structures(admission, origin) -> None:
    _tree_f, content_f = _write_blocks(origin, "notes/blocks.json", {"b1": "ok"}, author=ALICE)
    doc_id = content_f.doc_id
    base = origin.state(doc_id)

    def _forge_blocks(mutate, *, target_doc_id: str = doc_id, target_base: bytes = base):
        def edit(doc, author) -> None:
            mutate(doc)
            doc.get("__orgfs_authors__", type=Map)[author] = True
            doc.get("__orgfs__", type=Map)["c"] = 9
        return forge_update(target_doc_id, edit, author=ALICE, client_id=4, base=target_base)

    receiver = origin.clone(90)
    _rejected(
        deliver(admission, receiver, _forge_blocks(lambda d: d.get("blocks", type=Map).__setitem__("big", "x" * (ORGFS_TEXT_MAX + 1)))),
        "too-large",
    )
    _rejected(
        deliver(admission, receiver, _forge_blocks(lambda d: d.get("blocks", type=Map).__setitem__("k" * 100, "v" * (ORGFS_TEXT_MAX - 50)))),
        "too-large",
    )
    _rejected(
        deliver(admission, receiver, _forge_blocks(lambda d: d.get("blocks", type=Map).__setitem__("bad-int", 123))),
        "invalid-argument",
    )
    _rejected(
        deliver(admission, receiver, _forge_blocks(lambda d: d.get("blocks", type=Map).__setitem__("bad-map", Map({"x": "y"})))),
        "invalid-argument",
    )
    _rejected(
        deliver(admission, receiver, _forge_blocks(lambda d: d.get("blocks", type=Map).__setitem__("bad-text", Text("nested")))),
        "invalid-argument",
    )
    _rejected(
        deliver(admission, receiver, _forge_blocks(lambda d: d.get("blocks", type=Map).__setitem__("", "empty-key"))),
        "invalid-argument",
    )
    _rejected(
        deliver(admission, receiver, _forge_blocks(lambda d: d.get("blocks", type=Map).pop("b1"))),
        "invalid-argument",
    )
    _rejected(
        deliver(admission, receiver, _forge_blocks(lambda d: d.get("text", type=Text).insert(0, "smuggled"))),
        "invalid-argument",
    )
    _rejected(
        deliver(admission, receiver, _forge_blocks(lambda d: d.get("smuggled", type=Text).insert(0, "extra"))),
        "invalid-argument",
    )

    plain_doc_id = _doc_id(origin, "notes/a.md")
    _rejected(
        deliver(
            admission,
            receiver,
            _forge_blocks(
                lambda d: d.get("blocks", type=Map).__setitem__("b1", "flip"),
                target_doc_id=plain_doc_id,
                target_base=origin.state(plain_doc_id),
            ),
        ),
        "invalid-argument",
    )

    fresh_receiver = origin.clone(91)
    fresh_tree, fresh_content = origin.write_text("notes/new-bad.json", "", author=ALICE)
    assert deliver(admission, fresh_receiver, fresh_tree) == Accepted()
    def _bad_root(doc, author) -> None:
        doc.get("blocks", type=Array).append("not-a-map")
        doc.get("__orgfs_authors__", type=Map)[author] = True
        doc.get("__orgfs__", type=Map)["c"] = 1
    _rejected(
        deliver(admission, fresh_receiver, forge_update(fresh_content.doc_id, _bad_root, author=ALICE, client_id=7)),
        "invalid-argument",
    )


def _edit_map(replica, doc_id, edit):
    from mobe.core.edge.adapters.storage.replicated_spaces.membership.authorship import local_commit

    def write(doc):
        with local_commit(doc, "content", ALICE):
            edit(doc)

    return replica._edit(doc_id, write)


@pytest.mark.parametrize("atomic", [True, False])
def test_atomic_json_and_regular_blocks_keep_their_remote_kind(admission, origin, atomic):
    from mobe.core.edge.adapters.storage.replicated_spaces.document import blocks

    value = blocks.encode({"one": "value"})
    if atomic:
        doc_id = _doc_id(origin, DEVICE)
        receiver = origin.clone(90)
        first = _edit_map(origin, doc_id, lambda doc: blocks.replace_atomic_json(doc, value))
        assert deliver(admission, receiver, first) == Accepted()
    else:
        _, first = _write_blocks(origin, "notes/blocks.json", {"one": "value"}, author=ALICE)
        doc_id = first.doc_id
        receiver = origin.clone(90)
    before = receiver.staged(doc_id).materialize()
    assert before.is_atomic_json is atomic
    convert = blocks.replace_blocks if atomic else blocks.replace_atomic_json
    trial = _edit_map(origin.clone(12), doc_id, lambda doc: convert(doc, value))
    result = deliver(admission, receiver, trial)
    _rejected(result, "invalid-argument")
    assert result.detail["reason"] == "document-kind-mismatch"
    assert receiver.staged(doc_id).materialize() == before
    edit = blocks.replace_atomic_json if atomic else blocks.replace_blocks
    next_value = blocks.encode({"one": "next"})
    followup = _edit_map(origin, doc_id, lambda doc: edit(doc, next_value))
    assert deliver(admission, receiver, followup) == Accepted()
    assert receiver.staged(doc_id).materialize().text == next_value


@pytest.mark.parametrize(("root", "key", "value"), [
    ("atomic_json", "extra", "unexpected"),
    ("blocks", "extra", "unexpected"),
    ("blocks", "__mobe_atomic_json__", "unexpected"),
    ("blocks", "__mobe_atomic_json__", None),
    ("atomic_json", "value", 42),
    ("atomic_json", "value", "not-json"),
    ("atomic_json", "value", "[]"),
])
def test_atomic_json_requires_one_object_and_one_marker(admission, origin, root, key, value):
    from mobe.core.edge.adapters.storage.replicated_spaces.document import blocks

    doc_id = _doc_id(origin, DEVICE)
    receiver = origin.clone(90)
    initial = _edit_map(origin, doc_id, lambda doc: blocks.replace_atomic_json(doc, '{"a":1}'))
    assert deliver(admission, receiver, initial) == Accepted()

    def edit(doc):
        target = doc.get(root, type=Map)
        if value is None:
            del target[key]
        else:
            target[key] = value

    before = receiver.staged(doc_id).materialize()
    trial = _edit_map(origin, doc_id, edit)
    result = deliver(admission, receiver, trial)
    _rejected(result, "invalid-argument")
    assert result.detail["reason"] == "blocks-format"
    assert receiver.staged(doc_id).materialize() == before
