"""Assemble the User Cell device history over this daemon's owner-only homes."""

from collections.abc import Callable
from contextlib import AbstractContextManager

from mobe.core.app.composition.cells.spaces import CellSpaces
from mobe.core.domain.cells.kinds.user.interface import DeviceEvent, OwnerDeviceRecords as DeviceHistory
from mobe.core.domain.cells.ports import CellIdentity
from mobe.core.edge.adapters.storage.replicated_spaces.interface import OrgFsDeviceRecordStore


class OwnerDeviceRecords(DeviceHistory):
    def __init__(
        self, fs, identity: CellIdentity, *,
        authorize_write: Callable[[DeviceEvent], AbstractContextManager[CellIdentity]],
        verify_history: Callable[[CellIdentity, frozenset[DeviceEvent]], bool],
    ) -> None:
        super().__init__(
            OrgFsDeviceRecordStore(fs), identity, spaces=CellSpaces(fs),
            authorize_write=authorize_write, verify_history=verify_history,
        )
