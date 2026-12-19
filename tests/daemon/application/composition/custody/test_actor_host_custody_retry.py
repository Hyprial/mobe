"""ActorHostCustody must keep a failed host reachable for the retry.

``ActorHostRegistry.shutdown`` retains a host that refused to stop precisely
so a caller can retry.  Custody that drops its reference before the result is
known makes the second call a false success: the gateway close loop and the
transport close path both depend on ``False`` to keep retrying.
"""

from __future__ import annotations

import pytest

from mobe.core.runtime.ports import ActorHostCustody
from mobe.core.edge.adapters.transport.transport.session_actor import (
    TransportSessionAuthority,
)


class _Registry:
    def __init__(self, *results: bool) -> None:
        self._results = list(results)
        self.calls = 0
        self.owners: list[str] = []

    def host_for(self, owner: str) -> object:
        self.owners.append(owner)
        return object()

    def shutdown(self, timeout: float) -> bool:
        del timeout
        self.calls += 1
        return self._results.pop(0)


def _owned(registry: object) -> ActorHostCustody:
    custody = ActorHostCustody(owner="test", fallback=lambda: registry)  # type: ignore[arg-type,return-value]
    custody._registry = registry  # type: ignore[assignment]
    custody._host = object()  # type: ignore[assignment]
    return custody


def test_failed_shutdown_stays_owned_and_retries_the_same_registry() -> None:
    registry = _Registry(False, True)
    custody = _owned(registry)

    assert custody.shutdown(0.1) is False
    assert custody.owned is True, "a failed shutdown must keep the host's owner"
    assert custody.shutdown(0.1) is True
    assert registry.calls == 2, "the retry must reach the registry again"
    assert custody.owned is False


class _RaisingRegistry:
    def shutdown(self, timeout: float) -> bool:
        del timeout
        raise RuntimeError("registry shutdown failed")


def test_raising_shutdown_keeps_the_registry_reachable() -> None:
    custody = _owned(_RaisingRegistry())

    with pytest.raises(RuntimeError, match="registry shutdown failed"):
        custody.shutdown(0.1)
    assert custody.owned is True


def test_missing_host_and_fallback_raises_at_construction() -> None:
    with pytest.raises(ValueError, match="requires an actor_host or a fallback"):
        ActorHostCustody(owner="test")


def test_fallback_factory_is_lazy_and_owned() -> None:
    built: list[_Registry] = []

    def factory() -> _Registry:
        registry = _Registry(True)
        built.append(registry)
        return registry

    custody = ActorHostCustody(owner="lazy-owner", fallback=factory)  # type: ignore[arg-type]
    assert built == []
    assert custody.owned is False
    host = custody.host
    assert host is not None
    assert len(built) == 1
    assert built[0].owners == ["lazy-owner"]
    assert custody.owned is True
    assert custody.shutdown(0.1) is True
    assert built[0].calls == 1
    assert custody.owned is False


def test_transport_session_authority_requires_scheduler_or_factory() -> None:
    class _Native:
        config = object()

    with pytest.raises(ValueError, match="requires a scheduler or scheduler_factory"):
        TransportSessionAuthority(_Native(), actor_host=object())  # type: ignore[arg-type]
