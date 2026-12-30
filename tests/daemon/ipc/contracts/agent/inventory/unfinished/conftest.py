"""The stop races start from an Agent with a saved Pi selection."""

import pytest

from mobe.core.app.composition.cells.reconcile import CellReconcileStartBarrier
from tests.support.members.model_binding import save_agent_model


@pytest.fixture(autouse=True)
def configured_pi(app, tmp_path):
    app._cell_reconcile_barrier = CellReconcileStartBarrier(opened=False)
    save_agent_model(app, "foo", "pi", cwd=tmp_path)
