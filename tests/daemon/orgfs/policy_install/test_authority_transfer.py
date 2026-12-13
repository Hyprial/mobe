from dataclasses import replace

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.membership.snapshot import encode_snapshot
from mobe.core.runtime.ports import SpaceAdmissionSnapshot
from tests.daemon.orgfs.mesh.replication.state_support import open_state_peers


def test_member_replica_can_receive_the_committed_description(tmp_path, monkeypatch):
    for peers in open_state_peers(tmp_path, monkeypatch):
        owner = peers.add("node-owner", "user:owner")
        member = peers.add("node-member", "user:member")
        space_id = owner.fs.create_space("group-acme").space_id
        owner.fs.invite(space_id, member.author, "rw")
        owner.sync(space_id)
        member.fs.join(space_id)
        roster = owner.fs.read_space_members(space_id)
        first = SpaceAdmissionSnapshot(
            space_id, owner.author, 1, roster.revision, ((owner.author, "rw"), (member.author, "ro")),
        )
        owner.fs.install_admission_snapshot(space_id, first, expected_version=None)
        with pytest.raises(OrgFsError, match="not-owner"):
            member.fs.install_admission_snapshot(space_id, first, expected_version=None)
        with pytest.raises(OrgFsError, match="not-a-member"):
            owner.runtime.admission_description(space_id, "user:stranger")
        raw = owner.runtime.admission_description(space_id, member.author)
        assert raw == encode_snapshot(first)

        bad_digest = raw.replace(first.digest.encode(), b"0" * 64)
        for refused, reason in (
            (bad_digest, "invalid-argument"),
            (encode_snapshot(replace(first, space_id="another-space")), "invalid-argument"),
            (encode_snapshot(replace(first, owner=member.author)), "not-owner"),
            (encode_snapshot(replace(first, member_revision="before-sync")), "stale-write"),
        ):
            with pytest.raises(OrgFsError, match=reason):
                member.runtime.receive_admission_description(space_id, refused, expected_version=None)
            assert member.fs.read_admission_snapshot(space_id) is None

        assert member.runtime.receive_admission_description(space_id, raw, expected_version=None) == first
        assert member.fs.read_admission_snapshot(space_id) == first
        with pytest.raises(OrgFsError, match="not-a-member"):
            member.fs.write_text(space_id, "note", "rejected by installed mode")
        with pytest.raises(OrgFsError, match="stale-write"):
            member.runtime.receive_admission_description(space_id, raw, expected_version=1)
        second = replace(first, version=2)
        owner.fs.install_admission_snapshot(space_id, second, expected_version=1)
        raw_second = owner.runtime.admission_description(space_id, member.author)
        with pytest.raises(OrgFsError, match="stale-write"):
            member.runtime.receive_admission_description(space_id, raw_second, expected_version=None)
        assert member.fs.read_admission_snapshot(space_id) == first
        assert member.runtime.receive_admission_description(space_id, raw_second, expected_version=1) == second
