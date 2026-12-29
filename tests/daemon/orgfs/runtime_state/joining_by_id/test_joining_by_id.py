"""A space that is still being joined is not reachable by its id (#2790).

``spaces()`` hides such a space until the join is confirmed. Every call that
names it by id gives one answer until then: ``unavailable`` with the reason
``joining``. The join itself keeps its own access, so it still finishes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.kernel import DaemonRequestError

from ..gate.probe import MEMBER, ORG, OWNER, device
from ..support import Peer, Peers, eventually, text, tree

NODE = "node-join"
JOINING = ("unavailable", "joining")

BY_ID: dict[str, Callable[[Any, str], object]] = {
    "listed_space": lambda fs, space: fs.listed_space(space),
    "status": lambda fs, space: fs.status(space),
    "members": lambda fs, space: fs.members(space),
    "read_space_members": lambda fs, space: fs.read_space_members(space),
    "space_meta": lambda fs, space: fs.space_meta(space),
    "watch_meta": lambda fs, space: fs.watch_meta(space, lambda: None),
    "stat": lambda fs, space: fs.stat(space, "base.md"),
    "listdir": lambda fs, space: fs.listdir(space, ""),
    "read_text": lambda fs, space: fs.read_text(space, "base.md"),
    "read_text_snapshot": lambda fs, space: fs.read_text_snapshot(space, "base.md"),
    "read_bytes": lambda fs, space: fs.read_bytes(space, "base.md"),
    "entry_keys": lambda fs, space: fs.entry_keys(space, "base.entries"),
    "read_entries": lambda fs, space: fs.read_entries(space, "base.entries", ("first",)),
    "resolve": lambda fs, space: fs.resolve(space, "base.md"),
    "document_authors": lambda fs, space: fs.document_authors(space, "base.md"),
    "placement_view": lambda fs, space: fs.placement_view(space),
    "trash": lambda fs, space: fs.trash(space),
    "change_cursor": lambda fs, space: fs.change_cursor(space),
    "changes_since": lambda fs, space: fs.changes_since(space, "*", None),
    "watch": lambda fs, space: fs.watch(space, "*", lambda _event: None),
    "write_text": lambda fs, space: fs.write_text(space, "base.md", "changed"),
    "write_bytes": lambda fs, space: fs.write_bytes(space, "added.bin", b"added"),
    "put_entry": lambda fs, space: fs.put_entry(space, "base.entries", "added", "x"),
    "mkdir": lambda fs, space: fs.mkdir(space, "added"),
    "move": lambda fs, space: fs.move(space, "base.md", "moved.md"),
    "remove": lambda fs, space: fs.remove(space, "base.md"),
    "restore": lambda fs, space: fs.restore(space, "base.md"),
    "invite": lambda fs, space: fs.invite(space, "user:other", "rw"),
    "remove_member": lambda fs, space: fs.remove_member(space, "user:other"),
    "update_space_meta": lambda fs, space: fs.update_space_meta(space, {"added": "x"}),
}


@pytest.fixture
def peers(tmp_path: Path) -> Iterator[Peers]:
    group = Peers(tmp_path / "peers")
    try:
        yield group
    finally:
        group.close()


@pytest.fixture
def application(tmp_path: Path) -> Iterator[DaemonApplication]:
    app = DaemonApplication(
        state_dir=tmp_path / "state", socket_path=tmp_path / "daemon.sock", node_id=NODE,
        mobe_home=tmp_path / "home", owner=OWNER, **daemon_dependencies(),
    )
    try:
        yield app
    finally:
        app._close()
        app._close_home_lease()


def _held(peers: Peers, name: str = "team") -> tuple[Peer, str]:
    first = peers.add("node-first", OWNER)
    space = first.fs.create_space(name).space_id
    first.fs.write_text(space, "base.md", "base")
    first.fs.put_entry(space, "base.entries", "first", "1")
    first.sync(space)
    return first, space


def _before_the_end(fs: Any, space: str, action: Callable[[], None]) -> list[str]:
    """Run ``action`` once everything has arrived and the join is not confirmed yet."""

    complete, reached = fs.complete_join, []

    def completing(target: str, **kwargs: Any) -> object:
        if target == space and not reached:
            reached.append(target)
            action()
        return complete(target, **kwargs)

    fs.complete_join = completing
    return reached


def _answer(call: Callable[[], object]) -> object:
    try:
        call()
    except (OrgFsError, DaemonRequestError) as error:
        details = error.details if isinstance(error, OrgFsError) else error.data
        return error.code, (details or {}).get("reason")
    return "done"


def test_every_call_by_id_says_joining_and_the_join_still_finishes(peers: Peers) -> None:
    first, space = _held(peers)
    joiner = peers.add(NODE, OWNER)
    before, answers, names = tree(first.fs, space), {}, []

    def ask() -> None:
        assert space not in {info.space_id for info in joiner.fs.spaces()}
        with joiner.fs.join_reads():
            names.append(joiner.fs.space_meta(space)["name"])
        answers.update({name: _answer(lambda: call(joiner.fs, space)) for name, call in BY_ID.items()})

    reached = _before_the_end(joiner.fs, space, ask)
    assert joiner.fs.join(space).name == "team"

    assert reached and names == ["team"]
    assert answers == dict.fromkeys(BY_ID, JOINING)
    assert joiner.fs.listed_space(space) in joiner.fs.spaces()
    eventually(lambda: _same_text(joiner, space, "base"))
    peers.pull_all(space)
    assert tree(first.fs, space) == tree(joiner.fs, space) == before


def test_a_text_that_arrives_during_the_join_is_not_readable_by_id_yet(peers: Peers) -> None:
    first, space = _held(peers)
    joiner, answers = peers.add(NODE, OWNER), []

    def ask() -> None:
        first.fs.write_text(space, "late.md", "late")
        eventually(arrived)
        for call in (joiner.fs.stat, joiner.fs.read_text, joiner.fs.read_text_snapshot):
            answers.append(_answer(lambda: call(space, "late.md")))
        assert joiner.fs.placement_revision(space) is None

    def arrived() -> None:
        assert "late.md" in joiner.fs._registries[space].snapshots  # noqa: SLF001 - the table reads use

    reached = _before_the_end(joiner.fs, space, ask)
    joiner.fs.join(space)
    assert reached and answers == [JOINING] * 3
    assert text(joiner.fs, space, "late.md") == "late"


@pytest.mark.parametrize("hinted", [False, True])
def test_the_join_of_an_org_directory_reads_the_device_rows_it_brings(peers: Peers, hinted: bool) -> None:
    first = peers.add("node-first", OWNER)
    space = first.fs.create_space(ORG).space_id
    directory = OrgFsDirectoryStore(first.fs)
    directory.ensure_org_directory_roots(ORG)
    directory.put_device(ORG, device(OWNER, "node-first"))
    first.fs.invite(space, MEMBER, "rw")
    joiner = peers.add(NODE, MEMBER)
    if not hinted:
        joiner.runtime._device_owner_hint = None  # noqa: SLF001 - a node that knows no roster yet

    assert joiner.fs.join(space).name == ORG
    assert joiner.runtime._device_owner_index(space) == {"node-first": OWNER}  # noqa: SLF001 - kept from the join


def _same_text(peer: Peer, space: str, expected: str) -> None:
    assert text(peer.fs, space, "base.md") == expected


def test_a_finished_join_answers_by_id(peers: Peers) -> None:
    first, space = _held(peers)
    joiner = peers.add(NODE, OWNER)
    joiner.fs.join(space)
    joiner.fs.write_text(space, "joined.md", "joined")
    joiner = _reopened(joiner)
    assert text(joiner.fs, space, "joined.md") == "joined"
    joiner.fs.write_text(space, "again.md", "again")
    assert joiner.fs.space_meta(space)["name"] == joiner.fs.listed_space(space).name == "team"


def _reopened(peer: Peer) -> Peer:
    peer.reopen()
    return peer


REQUESTS = {
    "orgfs.ls": {}, "orgfs.stat": {"node": "base.md"}, "orgfs.read": {"node": "base.md", "waitSeconds": 0},
    "orgfs.status": {}, "orgfs.members": {}, "orgfs.trash": {}, "orgfs.watch": {},
    "orgfs.resolve": {"path": "base.md"},
    "orgfs.write": {"path": "base.md", "text": "changed"}, "orgfs.mkdir": {"path": "added"},
    "orgfs.move": {"source": "base.md", "destination": "moved.md"},
    "orgfs.remove": {"node": "base.md"}, "orgfs.restore": {"node": "base.md"},
    "orgfs.invite": {"user": "user:other"}, "orgfs.remove_member": {"user": "user:other"},
    "orgfs.checkout": {"enabled": True},
}


def test_requests_by_id_say_joining_until_the_join_is_confirmed(peers: Peers, application: DaemonApplication) -> None:
    first, space = _held(peers)
    runtime = application._require_orgfs_runtime()
    peers.device_owners[NODE] = OWNER
    runtime.bind_device_owner_hint(peers.device_owners.get)
    runtime.bind_transport(
        peers.network.add_node(NODE), supplier_online=peers.network.online_for(NODE),
        holder_candidates=lambda: peers.network.peers_of(NODE), observe_supplier_online=peers.network.observe_for(NODE),
    )
    answers: dict[str, object] = {}

    def ask() -> None:
        for method, extra in REQUESTS.items():
            answers[method] = _answer(lambda: application.dispatch_orgfs(method, {"spaceId": space, **extra}))

    reached = _before_the_end(runtime.facade, space, ask)
    assert application.dispatch_orgfs("orgfs.join", {"spaceId": space})["space_id"] == space

    assert reached and answers == dict.fromkeys(REQUESTS, JOINING)
    application.dispatch_orgfs("orgfs.write", {"spaceId": space, "path": "later.md", "text": "later"})


def test_a_change_to_a_space_that_is_not_listed_ends_before_the_store(
    application: DaemonApplication, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The join may finish between the two steps, so the first one must already refuse."""

    fs, reached = application._require_orgfs_runtime().facade, []
    for name in ("write_text", "mkdir", "invite"):
        monkeypatch.setattr(fs, name, lambda *_args, _name=name, **_kwargs: reached.append(_name))
    unknown = "00000000-0000-4000-8000-000000000001"
    for method in ("orgfs.write", "orgfs.mkdir", "orgfs.invite"):
        answer = _answer(lambda: application.dispatch_orgfs(method, {"spaceId": unknown, **REQUESTS[method]}))
        assert answer == ("unknown-space", None)
    assert reached == []


@pytest.mark.parametrize("name", ["team", "group-chat", "home"])
def test_a_new_space_takes_changes_at_once_and_after_a_restart(peers: Peers, name: str) -> None:
    peer = peers.add(NODE, OWNER)
    space = peer.fs.create_space(name).space_id
    peer.fs.write_text(space, "first.md", "first")
    peer.reopen()
    peer.fs.write_text(space, "second.md", "second")
    assert [text(peer.fs, space, path) for path in ("first.md", "second.md")] == ["first", "second"]


def test_the_checkout_of_a_departed_space_can_still_be_turned_off(
    application: DaemonApplication, monkeypatch: pytest.MonkeyPatch,
) -> None:
    space = application.dispatch_orgfs("orgfs.create", {"name": "team"})["space_id"]
    runtime, asked = application._require_orgfs_runtime(), []
    monkeypatch.setattr(runtime, "checkout", lambda *args: asked.append(args) or {"spaceId": args[0], "enabled": args[1]})
    assert runtime.facade.detach_space(space)
    assert application.dispatch_orgfs("orgfs.checkout", {"spaceId": space, "enabled": False})["enabled"] is False
    refused = _answer(lambda: application.dispatch_orgfs("orgfs.checkout", {"spaceId": space, "enabled": True}))
    assert refused == ("checkout-io", None)
    assert asked == [(space, False)]
