# Decision record (t1rd 2026-12-08, t26z's temporary-worktree report):
# - The CLI black-box runner builds every isolated command's environment from
#   the caller's. A MOBE_NODE_ID exported by the caller gave the isolated home
#   a node id, so the check that implicit start fails without one started a
#   real isolated daemon instead. The isolated environment must not carry it.
# - Only the three MOBE_NODE_ID values are asserted, never the environment
#   mapping, so a failure in CI cannot print the caller's other variables.
"""The CLI black-box runner keeps the caller's node identity out of its isolated home."""

from __future__ import annotations

import importlib.util
from pathlib import Path

RUNNER = Path(__file__).resolve().parents[3] / "contract" / "cli-blackbox" / "run.py"


def _runner_module(monkeypatch):
    monkeypatch.syspath_prepend(str(RUNNER.parent))
    spec = importlib.util.spec_from_file_location("cli_blackbox_run_under_test", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_isolated_environment_drops_the_callers_node_id(monkeypatch):
    monkeypatch.setenv("MOBE_NODE_ID", "contract-node")
    runner = _runner_module(monkeypatch).Runner("mobe", 1.0, "auto")
    try:
        isolated = runner.env(isolated=True).get("MOBE_NODE_ID")
        autostart = runner.env(isolated=True, drop=("MOBE_DAEMON_AUTOSTART",)).get(
            "MOBE_NODE_ID"
        )
        ambient = runner.env(isolated=False).get("MOBE_NODE_ID")
        assert (isolated, autostart, ambient) == (None, None, "contract-node")
    finally:
        runner.close()
