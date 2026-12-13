"""A serving daemon, not the install receipt, settles an interrupted apply."""

import json
import os
from types import SimpleNamespace

import pytest

from mobe import __version__
from mobe.core.app.application.startup import _StartupMixin
from mobe.core.app.autoupdate import read_last_run, reconcile_serving_restart, write_last_run
from mobe.core.app.updates import pending as obligations


@pytest.mark.parametrize(
    ("target", "old_epoch", "settled"),
    [(__version__, "old", True), ("0.0+other", "old", False), (__version__, "new", False)],
)
def test_publish_serving_generation_reconciles_pending(tmp_path, target, old_epoch, settled):
    pending = tmp_path / "autoupdate-pending-restart.json"
    pending.write_text(json.dumps({"version": target, "sha256": "b" * 64,
                                   "before": {"pid": os.getpid() + 1, "epoch": old_epoch}}))
    run = {"ok": True, "at": "test-run", "resolvedVersion": target, "resolvedSha256": "b" * 64,
           "wheelInstalled": True, "upgraded": False, "restartRequired": True}
    write_last_run(tmp_path, run)
    daemon = SimpleNamespace(state_dir=tmp_path, socket_path=tmp_path / "sock", node_id="node",
                             epoch="new", _log=lambda *args, **kwargs: None)
    _StartupMixin._write_pid_file(daemon)
    assert json.loads((tmp_path / "daemon.json").read_text())["epoch"] == "new"
    assert pending.exists() is not settled
    if not settled:
        assert read_last_run(tmp_path) == run
        return
    confirmed = read_last_run(tmp_path)
    assert confirmed["upgraded"] is True and confirmed["restartRequired"] is False
    assert confirmed["restart"]["after"] == {"pid": os.getpid(), "version": target, "epoch": "new"}
    write_last_run(tmp_path, {**run, "autoRestart": {"scheduled": True}})
    after_launch_report = read_last_run(tmp_path)
    assert after_launch_report["upgraded"] is True and after_launch_report["restartRequired"] is False
    assert after_launch_report["autoRestart"]["scheduled"] is True


def test_old_apply_cannot_clear_replacement_and_startup_leaves_unrelated_run(tmp_path):
    old = {"version": "1+old", "sha256": "a" * 64, "before": {"pid": 10}}
    current = {"version": "1+new", "sha256": "b" * 64, "before": {"pid": 20}}
    unrelated_run = {"ok": True, "resolvedVersion": "1+new", "resolvedSha256": "c" * 64,
                     "restartRequired": True, "upgraded": False}
    write_last_run(tmp_path, unrelated_run)
    obligations.write_pending_restart(tmp_path, old)
    obligations.write_pending_restart(tmp_path, current)
    obligations.clear_pending_restart(tmp_path, old)
    assert obligations.read_pending_restart(tmp_path) == current
    reconcile_serving_restart(tmp_path, {"pid": 30, "epoch": "new", "version": "1+old"})
    assert obligations.read_pending_restart(tmp_path) == current
    reconcile_serving_restart(tmp_path, {"pid": 30, "epoch": "new", "version": "1+new"})
    assert obligations.read_pending_restart(tmp_path) is None
    assert read_last_run(tmp_path) == unrelated_run
