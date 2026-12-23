# Decisions (phase F4, item 1, real-node finding R2-4, 2026-11-25;
# updated org-network-membership slice 4, 2026-12-11):
# - On the state runtime the leave request written by the leaving member
#   reaches the owner, ``list_leave_requests`` returns it and
#   ``leave_request_admitted`` (author set, ``memberAddedAt``) admits it.
# - Since slice 4 (org-network-membership design §3.2), the admitted root-org
#   leave document is itself the confirmation: the owner's sweep completes
#   ``RemovalJournal`` directly with ``reason='self-leave'``, removing the
#   member row, hiding the leave request, emitting ``org.leaves.processed``,
#   and propagating the removal to the member.
"""A member's leave request on the state runtime, end to end."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mobe.core.domain.cells.kinds.org.network.directory import (
    InvalidDeviceQuarantine,
    OrgFsDirectoryStore,
    leave_request_admitted,
)
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkService
from tests.support.org_keys.service import make_org_network_service
from mobe.core.domain.cells.kinds.user.device import DeviceRecord, write_device_record

from tests.support.tailnet_membership import (
    FakeMembershipSidecar,
    key,
    make_tailnet_service,
)

from ..support import Peers, eventually

ORG = "group-acme"
OWNER = "owner@example"
CAROL = "carol@example"


def _owner_service(owner_fs: Any, home: Path, logs: list[str]) -> OrgNetworkService:
    write_device_record(
        home,
        DeviceRecord(
            device_id="node-a",
            owner=OWNER,
            server_public=key("server-node-a"),
            client_public=key("client-node-a"),
        ),
    )
    sidecar = FakeMembershipSidecar()
    return make_org_network_service(
        fs=owner_fs,
        home=home,
        node_id="node-a",
        owner=OWNER,
        tailnet=make_tailnet_service(
            home,
            rpc=sidecar.membership_request,
            own_address=lambda: sidecar.local["address"],
        ),
        invalid_devices=InvalidDeviceQuarantine(),
        map_peer=None,
        unmap_peer=None,
        read_own_address=lambda: "tcp://10.0.0.2:7447#own-psk",
        now=lambda: datetime(2026, 10, 3, 12, 0, 0, tzinfo=UTC),
        logger=lambda _level, _domain, event, **_fields: logs.append(event),
    )


def _users(fs: Any, space_id: str) -> set[str]:
    return {member.user for member in fs.members(space_id)}


def _journals(home: Path) -> list[dict[str, Any]]:
    return [json.loads(path.read_text()) for path in (home / "tailnet/removals").glob("*.json")]


def test_a_leave_request_reaches_the_owner_and_completes_on_sweep(
    peers: Peers, tmp_path: Path
) -> None:
    owner = peers.add("node-a", f"user:{OWNER}")
    carol = peers.add("node-c", f"user:{CAROL}")
    home = tmp_path / "owner-home"
    home.mkdir()
    logs: list[str] = []
    service = _owner_service(owner.fs, home, logs)
    service.create(ORG)
    space_id = next(space.space_id for space in owner.fs.spaces() if space.name == ORG)
    owner.fs.invite(space_id, carol.author, "rw")
    owner.sync(space_id)
    carol.fs.join(space_id)
    added_at = next(row.added_at for row in carol.fs.members(space_id) if row.user == carol.author)

    OrgFsDirectoryStore(carol.fs).put_leave_request(
        ORG,
        CAROL,
        {"org": ORG, "user": CAROL, "deviceId": "node-c", "requestedAt": "t1", "memberAddedAt": added_at},
    )
    owner_store = OrgFsDirectoryStore(owner.fs)

    def arrived() -> None:
        assert CAROL in owner_store.list_leave_requests(ORG)

    eventually(arrived)
    assert leave_request_admitted(owner_store, lambda *_a, **_k: None, ORG, CAROL)

    logs.clear()
    assert service.process_leave_requests() == {
        "processed": [
            {
                "org": ORG,
                "user": CAROL,
                "removedDevices": [],
                "requestedAt": "t1",
            }
        ],
        "skipped": [],
        "unbound": [],
    }
    assert "org.leaves.processed" in logs
    (journal,) = _journals(home)
    assert journal["phase"] == "complete"
    assert journal["reason"] == "self-leave"
    assert journal["owner"] == CAROL
    assert _users(owner.fs, space_id) == {owner.author}
    assert owner_store.list_leave_requests(ORG) == {}

    def carol_sees_it() -> None:
        assert carol.author not in _users(carol.fs, space_id)

    eventually(carol_sees_it)
    assert service.process_leave_requests() == {"processed": [], "skipped": [], "unbound": []}
