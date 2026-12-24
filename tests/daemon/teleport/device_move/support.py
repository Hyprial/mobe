"""Two devices of one user that share a confirmed roster and a controlled key port."""

from __future__ import annotations

from mobe.core.edge.adapters.teleport import DeviceMoves
from mobe.core.runtime.ports import TailnetError
from mobe.core.runtime.ports.interface import DeviceRosters

ALICE, BOB = "u.alice", "u.bob"
LAPTOP, DESKTOP, PHONE, BOBS = "laptop", "desktop", "phone", "bobs"
OPERATION = "operation-1"


def row(device: str, uid: str = ALICE) -> dict:
    return {"uid": uid, "deviceId": device, "masterPublic": f"master-{device}", "serverPublic": f"server-{device}"}


def roster(space: str = "space", *, revision: str = "a" * 64, rows: tuple[dict, ...] | None = None) -> dict:
    members = (row(LAPTOP), row(DESKTOP), row(PHONE), row(BOBS, BOB)) if rows is None else rows
    return {"spaceId": space, "tailnetId": "net", "revision": revision, "tailnetRevision": 4, "members": list(members)}


class KeyBox:
    """Open a box only on the device it was sealed for, with the values it was sealed with."""

    def __init__(self) -> None:
        self.sealed: list[dict] = []
        self.failure: TailnetError | None = None

    def seal_move_key(self, params, *, deadline=None):
        if self.failure is not None:
            raise self.failure
        self.sealed.append(dict(params))
        return {"ciphertext": f"box-{len(self.sealed) - 1}"}

    def open_move_key(self, params, *, deadline=None):
        if self.failure is not None:
            raise self.failure
        index = params["ciphertext"].removeprefix("box-")
        stored = self.sealed[int(index)] if index.isdecimal() and int(index) < len(self.sealed) else None
        if (
            stored is None
            or any(stored[key] != params[key] for key in ("tailnetId", "spaceId", "revision", "tailnetRevision"))
            or any(
                stored["self" + key] != params["peer" + key] or stored["peer" + key] != params["self" + key]
                for key in ("MasterPublic", "ServerPublic")
            )
        ):
            raise TailnetError("Tailnet membership command failed.", code="BAD_REQUEST")
        return {"binding": dict(stored["binding"]), "payload": stored["payload"]}


def device(name: str, box: KeyBox, *, view: dict | None = None, **state) -> DeviceMoves:
    fields = {
        "uid": ALICE, "device_id": name, "in_organisation": True, "complete": True,
        "views": (view or roster(),), **state,
    }
    return DeviceMoves(lambda space_id=None: DeviceRosters(**fields), box)


def connected(operation: str = OPERATION, box: KeyBox | None = None):
    """The source end on the laptop and the target end on the desktop."""
    box = box or KeyBox()
    offer, source = device(LAPTOP, box).offer(operation, DESKTOP)
    return source, device(DESKTOP, box).accept(operation, offer)


def talking():
    """Both ends after the first request and its reply, when the source may send content."""
    source, target = connected()
    target.open(source.seal("prepare", b"", last=True))
    source.open(target.seal("ready", b"", last=True))
    return source, target
