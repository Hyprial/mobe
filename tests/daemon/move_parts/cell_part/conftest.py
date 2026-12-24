import pytest

from .support import devices


@pytest.fixture
def pair(tmp_path):
    made = devices(tmp_path)
    yield made
    made.old.registry.close()
    made.new.registry.close()
