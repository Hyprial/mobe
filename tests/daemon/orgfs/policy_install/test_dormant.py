# Decisions:
# - The installed admission description (``SpaceAdmissionSnapshot``) enforces
#   writes only once a controller installs it.  No production path installs
#   one yet: ``install_admission_snapshot`` has no application caller, so
#   every space runs with no snapshot.  This module pins that state as
#   equivalent to the behaviour before the description existed.  It uses only
#   the facade API that predates the description, so it passes unchanged on
#   the base commit and on this change; the difference is shown by mutation,
#   not by a red-then-green run.
# - Create, invite and leave are owner meta commits that never consult the
#   installed description, and join is refused by membership.  A pin that only
#   exercised them would pass even if the write gate locked every author out,
#   so the flows below always end in a write by each remaining author.
# - Dormant enforcement must not mean missing admission.  A stranger is still
#   refused at join and a read-only member is still refused at write by the
#   member-mode check that predates the description.
# - The nodes run on the in-process network (``StatePeers``) so the pin
#   covers replicated writes: what a peer pulls is admitted by the same
#   membership as on the base commit.
"""The flows before any admission description is installed."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from tests.daemon.orgfs.mesh.replication.state_support import StatePeers, open_state_peers
from tests.daemon.orgfs.runtime_state.support import eventually, text


@pytest.fixture
def state_peers(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Iterator[StatePeers]:
    yield from open_state_peers(tmp_path, monkeypatch)


def _assert(condition: bool) -> None:
    assert condition


def _raises_not_a_member(action) -> OrgFsError:
    with pytest.raises(OrgFsError) as raised:
        action()
    assert raised.value.code == "not-a-member"
    return raised.value


def test_create_invite_join_write_and_leave_run_as_before(state_peers: StatePeers) -> None:
    owner = state_peers.add("node-owner", "user:owner")
    member = state_peers.add("node-member", "user:member")
    space_id = owner.fs.create_space("team").space_id

    owner.fs.write_text(space_id, "before.md", "written before any invite")
    owner.fs.invite(space_id, member.author, "rw")
    owner.sync(space_id)
    assert member.fs.join(space_id).space_id == space_id

    member.fs.mkdir(space_id, "notes")
    member.fs.write_text(space_id, "notes/from-member.md", "member")
    owner.fs.write_text(space_id, "from-owner.md", "owner")
    state_peers.pull_all(space_id)
    eventually(lambda: _assert(text(owner.fs, space_id, "notes/from-member.md") == "member"))
    eventually(lambda: _assert(text(member.fs, space_id, "from-owner.md") == "owner"))
    assert text(member.fs, space_id, "before.md") == "written before any invite"

    owner.fs.remove_member(space_id, member.author)
    owner.fs.write_text(space_id, "after-leave.md", "owner still writes")
    eventually(lambda: _assert({row.user for row in member.fs.members(space_id)} == {owner.author}))
    refusal = _raises_not_a_member(lambda: member.fs.write_text(space_id, "late.md", "too late"))
    assert refusal.details == {"spaceId": space_id}
    state_peers.pull_all(space_id)
    eventually(lambda: _assert(text(owner.fs, space_id, "after-leave.md") == "owner still writes"))
    assert "late.md" not in {node.path for node in owner.fs.listdir(space_id, "", recursive=True)}

    owner.fs.invite(space_id, member.author, "rw")
    state_peers.pull_all(space_id)
    member.fs.write_text(space_id, "notes/rejoined.md", "back")
    state_peers.pull_all(space_id)
    eventually(lambda: _assert(text(owner.fs, space_id, "notes/rejoined.md") == "back"))


def test_a_stranger_is_still_refused_at_join_without_an_installed_description(
    state_peers: StatePeers,
) -> None:
    owner = state_peers.add("node-owner", "user:owner")
    stranger = state_peers.add("node-stranger", "user:stranger")
    space_id = owner.fs.create_space("team").space_id
    owner.fs.write_text(space_id, "shared.md", "owner")
    owner.sync(space_id)

    _raises_not_a_member(lambda: stranger.fs.join(space_id))
    assert space_id not in {info.space_id for info in stranger.fs.spaces()}


def test_a_read_only_member_is_still_refused_at_write_without_an_installed_description(
    state_peers: StatePeers,
) -> None:
    owner = state_peers.add("node-owner", "user:owner")
    reader = state_peers.add("node-reader", "user:reader")
    space_id = owner.fs.create_space("team").space_id
    owner.fs.invite(space_id, reader.author, "ro")
    owner.fs.write_text(space_id, "shared.md", "owner")
    owner.sync(space_id)

    assert reader.fs.join(space_id).space_id == space_id
    eventually(lambda: _assert(text(reader.fs, space_id, "shared.md") == "owner"))

    refusal = _raises_not_a_member(lambda: reader.fs.write_text(space_id, "mine.md", "read-only"))
    assert refusal.details == {"spaceId": space_id}
    with pytest.raises(OrgFsError) as raised:
        reader.fs.invite(space_id, "user:latecomer", "rw")
    assert raised.value.code == "not-owner"
    assert {row.user for row in owner.fs.members(space_id)} == {owner.author, reader.author}
