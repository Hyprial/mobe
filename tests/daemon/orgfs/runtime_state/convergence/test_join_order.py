# Decisions (#2837, gatekeeper2 and coordinator t1rd, 2026-12-25):
# - Every hint names commands that work as they stand: real ids, the directory
#   first.  Without a known directory the hint names the invitation instead.
# - An organization keyed by a UUID names its directory in the name of the ACL
#   space.  One with an older name is found by the name of its directory here.
"""What the user is told when the spaces of an organization are not open on this device."""

from __future__ import annotations

from pathlib import Path
import shutil
from uuid import uuid4

import pytest

from mobe.core.app.application.messaging.orgfs_binding import space_tailnet
from mobe.core.app.application.messaging.orgfs_binding import TailnetDeviceOwners
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.stores import org_join_message

from ..support import Peers, eventually

INVITATION = "`mobe org join <invitation link>`"
BUTTON = "「用邀请链接加入」"


def _command(space: str) -> str:
    return f"`mobe org fs space join {space}`"


class Org:
    """An organization of two members; ``member`` wrote one file to each space that no one else has."""

    def __init__(self, peers: Peers, legacy: bool) -> None:
        self.owner, self.member = peers.add("node-a", "user:a"), peers.add("node-b", "user:b")
        self.directory = str(uuid4())
        name = "group-acme" if legacy else f"group-{self.directory}"
        self.owner.fs.create_space(name, space_id=self.directory)
        self.acl = self.owner.fs.create_space(f"{name}-acl").space_id
        self.owner.fs.update_space_meta(self.directory, {"aclSpaceId": self.acl})
        self.spaces = (self.directory, self.acl)
        for space in self.spaces:
            self.owner.fs.invite(space, "user:b", "rw")
            self.owner.sync(space)
            self.member.fs.join(space)
        self.owner.close()
        for space in self.spaces:
            self.member.fs.write_text(space, "only-here.md", "kept")

    def path(self, space: str) -> Path:
        return self.member.runtime._spaces_root / space  # noqa: SLF001 - the marker of an unfinished join

    def leave_unfinished(self, *spaces: str, without: str | None = None) -> None:
        paths = [self.path(space) for space in spaces]
        lost = None if without is None else self.path(without)
        self.member.close()
        if lost is not None:
            shutil.rmtree(lost)
        for path in paths:
            (path / "join.pending").write_text("{}")
        self.member.open()
        roster = {"tailnetId": self.directory, "memberReady": True, "members": [
            {"deviceId": peer.node_id, "owner": peer.author, "state": "active"} for peer in (self.owner, self.member)
        ]}
        self.member.runtime.bind_device_owner_hint(TailnetDeviceOwners(
            lambda: {"tailnets": [roster]}, ttl=0.0, tailnet_of=lambda space: space_tailnet(self.member.fs, space),
        ))
        self.owner.open()

    def hint(self, space: str) -> str:
        with pytest.raises(OrgFsError) as refused:
            self.member.fs.space_meta(space)
        assert refused.value.details["reason"] == "kept-join-incomplete"
        return refused.value.message

    def refusal(self, space: str) -> str:
        with pytest.raises(OrgFsError) as refused:
            self.member.fs.join(space)
        assert (refused.value.code, refused.value.details["reason"]) == ("invalid-argument", "org-join-required")
        return refused.value.message


@pytest.fixture(params=[False, True], ids=["uuid-name", "older-name"])
def org(peers: Peers, request) -> Org:
    return Org(peers, request.param)


def _names_both_in_order(message: str, org: Org) -> None:
    assert message.count("mobe org fs space join") == 2
    assert 0 <= message.index(_command(org.directory)) < message.index(_command(org.acl))


def test_the_first_hint_lists_both_commands_in_order_and_they_work(org: Org) -> None:
    org.leave_unfinished(*org.spaces)

    _names_both_in_order(org.hint(org.acl), org)
    message = org.hint(org.directory)
    assert message.count("mobe org fs space join") == 1 and _command(org.directory) in message

    for space in org.spaces:
        org.member.fs.join(space)
        assert org.member.fs.read_text(space, "only-here.md")[0] == "kept"
    for space in org.spaces:
        eventually(lambda space=space: org.owner.fs.read_text(space, "only-here.md"))


def test_the_wrong_order_is_refused_with_both_commands_and_keeps_the_content(org: Org) -> None:
    org.leave_unfinished(*org.spaces)

    message = org.refusal(org.acl)

    _names_both_in_order(message, org)
    assert INVITATION in message and BUTTON in message
    assert org.path(org.acl).is_dir()
    for space in org.spaces:
        org.member.fs.join(space)
        assert org.member.fs.read_text(space, "only-here.md")[0] == "kept"


def test_the_first_hint_names_one_command_while_the_directory_is_open(org: Org) -> None:
    org.leave_unfinished(org.acl)

    message = org.hint(org.acl)

    assert message.count("mobe org fs space join") == 1 and _command(org.acl) in message
    org.member.fs.join(org.acl)
    assert org.member.fs.read_text(org.acl, "only-here.md")[0] == "kept"


def test_an_unknown_directory_leads_to_an_invitation(peers: Peers) -> None:
    org = Org(peers, legacy=True)
    org.leave_unfinished(org.acl, without=org.directory)

    for message in (org.hint(org.acl), org.refusal(org.acl)):
        assert "mobe org fs space join" not in message
        assert INVITATION in message and BUTTON in message


def test_a_directory_that_needs_the_organization_leads_to_an_invitation(tmp_path: Path) -> None:
    message = org_join_message(tmp_path, "space-1", f"group-{uuid4()}")

    assert "mobe org fs space join" not in message
    assert INVITATION in message and BUTTON in message
