"""Synthetic authority confirmations and a key envelope service for two in-memory ends."""

from __future__ import annotations

from collections.abc import Mapping
from importlib import import_module
from pathlib import Path
from threading import Lock
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
PORT = "mobe.core.runtime.ports.device_move"
ADAPTER = "mobe.core.edge.adapters.transport.transport.teleport"
OWNER = "u.synthetic-owner"
OTHER_OWNER = "u.synthetic-other"
SOURCE = "source-device"
TARGET = "target-device"
OTHER_DEVICE = "other-device"
OPERATION = "move-one"


def project_package(name: str) -> ModuleType:
    entry = ROOT.joinpath("src", *name.split("."), "__init__.py")
    assert entry.is_file(), f"B3a requires the {name} package to exercise its device move behavior"
    return import_module(name)


def port() -> ModuleType:
    return project_package(PORT)


def adapter() -> ModuleType:
    return project_package(ADAPTER)


def row(device: str, uid: str = OWNER) -> dict[str, str]:
    return {"deviceId": device, "uid": uid, "masterPublic": f"master-{device}", "serverPublic": f"server-{device}"}


def roster(
    *, space: str = "synthetic-space", revision: str = "a" * 64, tailnet_revision: int = 4,
    members: tuple[dict[str, str], ...] | None = None,
) -> dict[str, Any]:
    return {
        "spaceId": space,
        "tailnetId": "synthetic-network",
        "revision": revision,
        "tailnetRevision": tailnet_revision,
        "members": list((row(SOURCE), row(TARGET), row(OTHER_DEVICE)) if members is None else members),
    }


def snapshot(device_id: str, **overrides: Any) -> Any:
    fields = {
        "uid": OWNER, "device_id": device_id, "in_organisation": True, "complete": True, "views": (roster(),),
        **overrides,
    }
    return port().DeviceRosters(**fields)


class KeyBox:
    """Opaque synthetic handles with independent checks for each endpoint and roster context."""

    def __init__(self) -> None:
        self.sealed: list[dict[str, Any]] = []
        self.opened: list[dict[str, Any]] = []
        self.failure: BaseException | None = None
        self._lock = Lock()

    def seal_move_key(self, params: Mapping[str, Any], *, deadline: float | None = None) -> dict[str, Any]:
        if self.failure is not None:
            raise self.failure
        assert deadline is not None and deadline > 0
        with self._lock:
            handle = f"synthetic-box-{len(self.sealed)}"
            self.sealed.append(dict(params))
        return {"ciphertext": handle}

    def open_move_key(self, params: Mapping[str, Any], *, deadline: float | None = None) -> dict[str, Any]:
        if self.failure is not None:
            raise self.failure
        assert deadline is not None and deadline > 0
        handle = params["ciphertext"].removeprefix("synthetic-box-")
        with self._lock:
            self.opened.append(dict(params))
            sealed = self.sealed[int(handle)] if handle.isdecimal() and int(handle) < len(self.sealed) else None
        if sealed is None or any(
            sealed[field] != params[field] for field in ("spaceId", "tailnetId", "revision", "tailnetRevision")
        ):
            raise ValueError("synthetic envelope context mismatch")
        for field in ("MasterPublic", "ServerPublic"):
            if sealed[f"self{field}"] != params[f"peer{field}"] or sealed[f"peer{field}"] != params[f"self{field}"]:
                raise ValueError("synthetic envelope endpoint mismatch")
        return {"payload": sealed["payload"], "binding": dict(sealed["binding"])}


def device(box: KeyBox, reader, *, limits=None):
    boundary = port()
    return adapter().DeviceMoves(
        reader, box, failure=boundary.move_failure, limits=boundary.MoveLimits() if limits is None else limits,
    )


def endpoint(device_id: str, box: KeyBox, *, limits=None, **overrides: Any):
    return device(box, lambda _space=None: snapshot(device_id, **overrides), limits=limits)


def connected(*, operation: str = OPERATION, limits=None):
    box = KeyBox()
    offer, source = endpoint(SOURCE, box, limits=limits).offer(operation, TARGET)
    target = endpoint(TARGET, box, limits=limits).accept(operation, offer)
    return source, target


def confirm_first_block(source, target) -> tuple[str, bytes, bool]:
    target.open(source.seal("prepare", b"synthetic request", last=True))
    reply = target.seal("ready", b"synthetic ready", last=True)
    return block_values(source.open_reply([reply]))


def block_values(block) -> tuple[str, bytes, bool]:
    return block.kind, block.data, block.last
