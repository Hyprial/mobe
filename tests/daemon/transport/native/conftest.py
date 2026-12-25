from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.support.runtime.native_transport import warm_native_transport_runtime


@pytest.fixture(scope="session", autouse=True)
def _warm_native_transport():
    warm_native_transport_runtime()


@pytest.fixture
def default_runtime_tuning():
    return SimpleNamespace(
        lock_wait_seconds=30.0,
        put_slow_seconds=5.0,
        callback_queue_capacity=4096,
        query_queue_capacity=512,
    )
