"""One member that joined an organization, for every test of this package."""

import pytest

from tests.daemon.orgfs.lifecycle.retained.support import Departure


@pytest.fixture
def departure(tmp_path):
    case = Departure(tmp_path)
    try:
        yield case
    finally:
        case.peers.close()
