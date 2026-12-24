"""A broken projection costs the projection answers, not the space's membership or its removal.

Only the entries that answer from nodes, documents, history or events refuse a
space whose rebuild failed. Listing, membership, metadata and placement still
answer, so a broken space can be purged, an org can be left, and one broken
sibling does not stop a loop over the other spaces.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from mobe.core.app.application.netendpoints.org_admission import _admission_scope
from mobe.core.app.composition.cells.spaces import OWNER_HOME_KIND, OWNER_HOME_NAME, CellSpaces
from mobe.core.app.composition.conversations.placement import OwnerHomePlacement
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError

from ..runtime_state.support import Peers

OWNER = "user:owner"
MEMBER = "user:member"


def _join(source, target, space_id: str) -> None:
    if source.author != target.author:
        source.fs.invite(space_id, target.author, "rw")
    source.sync(space_id)
    assert target.fs.join(space_id, timeout=6).space_id == space_id


def _org_pair(node) -> tuple[str, str]:
    space_id = str(uuid4())
    node.fs.create_space("group-" + space_id, space_id=space_id)
    acl_id = node.fs.create_space("group-" + space_id + "-acl").space_id
    node.fs.update_space_meta(space_id, {"aclSpaceId": acl_id})
    return space_id, acl_id


def test_purge_of_a_broken_space(tmp_path: Path) -> None:
    peers = Peers(tmp_path)
    try:
        local = peers.add("local", OWNER)
        space_id = local.fs.create_space("broken-one").space_id
        local.fs.write_text(space_id, "a.md", "hi")
        local.fs._registry(space_id).broken = True
        assert local.runtime is not None
        assert local.runtime.purge_space(space_id) == {
            "purged": True,
            "localOnly": True,
            "spaceId": space_id,
        }
    finally:
        peers.close()


def test_leaving_an_org_whose_own_directory_is_broken(tmp_path: Path) -> None:
    peers = Peers(tmp_path)
    try:
        owner = peers.add("owner", OWNER)
        member = peers.add("member", MEMBER)
        space_id, acl_id = _org_pair(owner)
        org_name = "group-" + space_id
        _join(owner, member, space_id)
        _join(owner, member, acl_id)
        member.fs._registry(space_id).broken = True
        assert member.runtime is not None
        member.runtime.discard_member_replicas(
            org_name, space_id, acl_id, expected_owner=OWNER, operation_id="op1"
        )
        assert [space.space_id for space in member.fs.spaces()] == []
    finally:
        peers.close()


def test_leaving_a_healthy_org_with_a_broken_sibling(tmp_path: Path) -> None:
    peers = Peers(tmp_path)
    try:
        owner = peers.add("owner", OWNER)
        member = peers.add("member", MEMBER)
        broken_id, broken_acl = _org_pair(owner)
        kept_id, kept_acl = _org_pair(owner)
        for space_id in (broken_id, broken_acl, kept_id, kept_acl):
            _join(owner, member, space_id)
        member.fs._registry(broken_id).broken = True
        assert member.runtime is not None
        member.runtime.discard_member_replicas(
            "group-" + kept_id, kept_id, kept_acl, expected_owner=OWNER, operation_id="op2"
        )
        assert sorted(space.space_id for space in member.fs.spaces()) == sorted(
            [broken_id, broken_acl]
        )
    finally:
        peers.close()


def test_owner_home_search_with_a_broken_sibling(tmp_path: Path) -> None:
    peers = Peers(tmp_path)
    try:
        local = peers.add("local", OWNER)
        broken_home = local.fs.create_space(OWNER_HOME_NAME).space_id
        healthy_home = local.fs.create_space(OWNER_HOME_NAME).space_id
        local.fs.update_space_meta(healthy_home, {"kind": OWNER_HOME_KIND})
        local.fs._registry(broken_home).broken = True
        found = CellSpaces(local.fs).home_spaces(OWNER)
        assert [home.space_id for home in found] == [healthy_home]
    finally:
        peers.close()


def test_chat_placement_with_a_broken_sibling(tmp_path: Path) -> None:
    peers = Peers(tmp_path)
    try:
        local = peers.add("local", OWNER)
        broken_chat = local.fs.create_space("mobe-chat").space_id
        healthy_chat = local.fs.create_space("mobe-chat").space_id
        local.fs.invite(healthy_chat, MEMBER, "rw")
        local.fs.update_space_meta(
            healthy_chat, {"kind": "mobe-chat", "owners": sorted([OWNER, MEMBER])}
        )
        local.fs._registry(broken_chat).broken = True
        placement = OwnerHomePlacement(None)
        assert placement.participant_spaces(local.fs, (OWNER, MEMBER)) == (healthy_chat,)
    finally:
        peers.close()


def test_admission_scope_walks_past_a_broken_sibling(tmp_path: Path) -> None:
    peers = Peers(tmp_path)
    try:
        local = peers.add("local", OWNER)
        broken_id, _broken_acl = _org_pair(local)
        target_id, target_acl = _org_pair(local)
        local.fs.update_space_meta(target_id, {"aclSpaceId": target_acl, "tailnetId": "tn2"})
        local.fs._registry(broken_id).broken = True
        with pytest.raises(OrgFsError) as error:
            _admission_scope(local.fs, target_acl)
        assert error.value.code != "unavailable"
        assert error.value.code == "invalid-argument"
        assert error.value.details["reason"] == "invalid-org-admission-binding"
    finally:
        peers.close()


def test_broken_space_refuses_only_projection_answers(tmp_path: Path) -> None:
    peers = Peers(tmp_path)
    try:
        local = peers.add("local", OWNER)
        space_id = local.fs.create_space("broken-reads").space_id
        doc = local.fs.write_text(space_id, "a.md", "hello")
        local.fs.write_bytes(space_id, "b.bin", b"bin-data")
        registry = local.fs._registry(space_id)
        registry.store.load = lambda _doc_id: (_ for _ in ()).throw(OSError("disk gone"))
        assert local.fs._rebuild(local.fs._space(space_id), registry) is False
        assert registry.broken and not registry.snapshots
        for read in (
            lambda: local.fs.stat(space_id, "a.md"),
            lambda: local.fs.stat(space_id, f"id:{doc.node_id}"),
            lambda: local.fs.resolve(space_id, "a.md"),
            lambda: local.fs.listdir(space_id, ""),
            lambda: local.fs.trash(space_id),
            lambda: local.fs.read_text(space_id, "a.md"),
            lambda: local.fs.read_text_snapshot(space_id, "a.md"),
            lambda: local.fs.read_bytes(space_id, "b.bin"),
            lambda: local.fs.changes_since(space_id, "*"),
            lambda: local.fs.change_cursor(space_id),
            lambda: local.fs.watch(space_id, "*", lambda event: None),
        ):
            with pytest.raises(OrgFsError) as error:
                read()
            assert error.value.code == "unavailable"
        assert [space.space_id for space in local.fs.spaces()] == [space_id]
        assert local.fs.members(space_id)
        assert local.fs.space_meta(space_id) is not None
        assert local.fs.placement_view(space_id).space_id == space_id
    finally:
        peers.close()
