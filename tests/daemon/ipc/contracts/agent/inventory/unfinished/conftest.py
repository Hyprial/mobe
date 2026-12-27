"""The stop races start from an Agent with a saved Pi selection."""

import pytest

from tests.support.members.model_binding import save_agent_model


@pytest.fixture(autouse=True)
def configured_pi(app, tmp_path):
    save_agent_model(app, "foo", "pi", cwd=tmp_path)
