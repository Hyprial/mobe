"""Application capabilities consumed by mobile pairing, admission, and streaming."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any, Protocol, runtime_checkable

from ..daemon import DaemonServiceReadinessPort


class MobileSubscription(Protocol):
    def next_frame(self, cancelled: Callable[[], bool], /) -> dict[str, Any] | None: ...


class OpenMobileSubscription(Protocol):
    def __call__(
        self, params: dict[str, Any], /, *, authorize: Callable[[], bool],
    ) -> AbstractContextManager[MobileSubscription]: ...


class ExposeMobileIngress(Protocol):
    def __call__(self, port: int, target: str, /, *, unexpose_previous: bool) -> None: ...


@runtime_checkable
class MobilePort(DaemonServiceReadinessPort, Protocol):
    """Mobile capabilities can be independently absent while the app remains callable."""

    @property
    def owner(self) -> str | None: ...

    @property
    def is_restore_complete(self) -> Callable[[], bool] | None: ...

    @property
    def trusted_owner_uid(self) -> Callable[[], str | None] | None: ...

    @property
    def mobile_owner_name(self) -> Callable[[], str | None] | None: ...

    @property
    def mobile_access_store(self) -> Callable[[], object] | None: ...

    @property
    def mobile_forwarding_server_public(self) -> Callable[[], str | None] | None: ...

    @property
    def mobile_forwarding_intro(self) -> Callable[[], tuple[str, str] | None] | None: ...

    @property
    def mobile_ingress_target(self) -> Callable[[], str | None] | None: ...

    @property
    def mobile_expose(self) -> ExposeMobileIngress | None: ...

    @property
    def mobile_unexpose(self) -> Callable[[], None] | None: ...

    @property
    def open_subscription(self) -> OpenMobileSubscription | None: ...
