from __future__ import annotations

import pytest

from tests.support.runtime.native_transport import warm_native_transport_runtime


@pytest.fixture(scope="session", autouse=True)
def _warm_native_transport():
    warm_native_transport_runtime()
