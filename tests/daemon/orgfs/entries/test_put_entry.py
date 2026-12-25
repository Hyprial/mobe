"""One entry of a block document is written and read without the rest of it (#2636)."""

from __future__ import annotations

import json
import threading

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document import blocks
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _ContentDocument
from tests.daemon.orgfs.coordinator.support import Node, doc_id_of

PATH = "conversations/a.conversation"


@pytest.fixture
def node():
    made = Node("user:a", "na")
    yield made
    made.close()


@pytest.fixture
def space(node):
    space = node.fs.create_space("home").space_id
    node.fs.mkdir(space, "conversations")
    return space


def reopened(node: Node, space: str) -> Node:
    """What a new process finds on disk."""

    from tests.daemon.orgfs.coordinator.support import clone_node

    return clone_node(node, space, node.author, node.node_id)


def pull(target: Node, to: str, source: Node, of: str, path: str = PATH) -> None:
    """Hand the change ``target`` lacks to it, between two files made separately."""

    mine, theirs = target.fs.sync_host(to), source.fs.sync_host(of)
    here, there = doc_id_of(target.fs, to, path), doc_id_of(source.fs, of, path)
    update, vector = theirs.read_update(there, mine.read_vectors((here,))[here])
    mine.apply_remote(here, update, vector, source.node_id)


def test_a_document_is_created_and_grows_by_entries(node, space) -> None:
    node.fs.put_entry(space, PATH, "one", "1")
    node.fs.put_entry(space, PATH, "two", "2")
    assert set(node.fs.entry_keys(space, PATH)) == {"one", "two"}
    assert node.fs.read_entries(space, PATH, ("two", "none")) == {"two": "2"}
    assert json.loads(node.fs.read_text(space, PATH)[0]) == {"one": "1", "two": "2"}
    again = reopened(node, space)
    assert again.fs.read_entries(space, PATH, ("one", "two")) == {"one": "1", "two": "2"}
    again.close()


def test_the_rest_is_never_encoded_decoded_or_compared(node, space, monkeypatch) -> None:
    for index in range(50):
        node.fs.put_entry(space, PATH, f"k{index}", "x")
    seen: list[str] = []

    def spy(name):
        def refuse(*arguments, **options):
            seen.append(name)
            raise AssertionError(f"{name} handles the whole document")

        return refuse

    for name in ("decode", "materialize", "replace_blocks"):
        monkeypatch.setattr(blocks, name, spy(name))
    monkeypatch.setattr(_ContentDocument, "value", spy("value"))
    node.fs.put_entry(space, PATH, "new", "y")
    assert node.fs.read_entries(space, PATH, ("new",)) == {"new": "y"}
    assert len(node.fs.entry_keys(space, PATH)) == 51
    assert seen == []


def test_the_recorded_size_is_the_exact_size(node, space) -> None:
    for key, value in (("a", "1"), ("b", "\u4f60\n\""), ("c", "")):
        info = node.fs.put_entry(space, PATH, key, value)
        assert info.size == len(node.fs.read_text(space, PATH)[0].encode())
    info = node.fs.put_entry(space, PATH, "a", "much longer", replace=True)
    assert info.size == len(node.fs.read_text(space, PATH)[0].encode())


def test_the_same_entry_again_saves_nothing_and_another_value_is_refused(node, space) -> None:
    first = node.fs.put_entry(space, PATH, "one", "1")
    assert node.fs.put_entry(space, PATH, "one", "1").version == first.version
    with pytest.raises(OrgFsError) as refused:
        node.fs.put_entry(space, PATH, "one", "2")
    assert (refused.value.code, refused.value.details["reason"]) == ("stale-write", "entry-exists")
    node.fs.put_entry(space, PATH, "one", "2", replace=True)
    assert node.fs.read_entries(space, PATH, ("one",)) == {"one": "2"}


def test_a_text_document_and_bad_entries_are_refused(node, space) -> None:
    node.fs.write_text(space, "note.md", "text")
    for path, key, value in (("note.md", "a", "b"), (PATH, "", "b"), (PATH, "a", "\ud800"), (PATH, "a", 3)):
        with pytest.raises(OrgFsError) as refused:
            node.fs.put_entry(space, path, key, value)
        assert refused.value.code == "invalid-argument"
    with pytest.raises(OrgFsError) as refused:
        node.fs.put_entry(space, PATH, "a", "x" * (4 * 1024 * 1024))
    assert refused.value.code == "too-large"
    assert node.fs.read_text(space, "note.md")[0] == "text"
    with pytest.raises(OrgFsError):
        node.fs.stat(space, PATH)


def test_two_threads_create_and_append_at_once(node, space) -> None:
    ready, failures = threading.Barrier(2), []

    def append(name: str) -> None:
        try:
            ready.wait()
            for index in range(40):
                node.fs.put_entry(space, PATH, f"{name}{index}", name)
        except BaseException as error:
            failures.append(error)

    threads = [threading.Thread(target=append, args=(name,)) for name in "ab"]
    [thread.start() for thread in threads]
    [thread.join(60) for thread in threads]
    assert failures == []
    assert set(node.fs.entry_keys(space, PATH)) == {f"{name}{index}" for name in "ab" for index in range(40)}


def test_a_change_names_its_keys_here_and_on_the_other_device(node, space) -> None:
    other = Node("user:b", "nb")
    theirs = other.fs.create_space("home").space_id
    other.fs.mkdir(theirs, "conversations")
    node.fs.put_entry(space, PATH, "a1", "1")
    other.fs.put_entry(theirs, PATH, "b1", "1")
    here, there = [], []
    node.fs.watch(space, "conversations/*.conversation", lambda event: here.append(event.entries))
    other.fs.watch(theirs, "conversations/*.conversation", lambda event: there.append(event.entries))
    node.fs.put_entry(space, PATH, "a2", "2")
    pull(other, theirs, node, space)
    pull(node, space, other, theirs)
    pull(other, theirs, node, space)
    other.fs.close_effects(timeout=5.0)
    node.fs.close_effects(timeout=5.0)
    assert here == [("a2",), ("b1",)]
    assert [sorted(keys) for keys in there] == [["a1", "a2"]]
    assert node.fs.read_text(space, PATH)[0] == other.fs.read_text(theirs, PATH)[0]
    other.close()


def test_a_text_read_after_an_entry_sees_it(node, space) -> None:
    node.fs.put_entry(space, PATH, "one", "1")
    assert "two" not in node.fs.read_text(space, PATH)[0]
    node.fs.put_entry(space, PATH, "two", "2")
    assert json.loads(node.fs.read_text(space, PATH)[0]) == {"one": "1", "two": "2"}


def test_two_histories_with_the_same_key_agree(node, space) -> None:
    other = Node("user:b", "nb")
    theirs = other.fs.create_space("home").space_id
    other.fs.mkdir(theirs, "conversations")
    node.fs.put_entry(space, PATH, "mark", "from a")
    other.fs.put_entry(theirs, PATH, "mark", "from b")
    pull(other, theirs, node, space)
    pull(node, space, other, theirs)
    assert node.fs.read_entries(space, PATH, ("mark",)) == other.fs.read_entries(theirs, PATH, ("mark",))
    other.close()
