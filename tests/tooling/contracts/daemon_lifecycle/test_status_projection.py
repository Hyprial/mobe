from __future__ import annotations

from pathlib import Path
import runpy
import sys

import pytest

from mobe.kernel import ActorHost


RUNNER = Path(__file__).resolve().parents[4] / "contract/daemon-lifecycle/run.py"


@pytest.mark.parametrize("interrupt", [False, True])
def test_status_contract_drains_refresh_before_stopping_host(monkeypatch, interrupt):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    runner = runpy.run_path(str(RUNNER))
    exercise = runner["exercise_status_projection"]
    authority = runner["CoalescedRefreshAuthority"]
    close, shutdown = authority.close, ActorHost.shutdown
    stopped = []

    def drain(owner):
        result = close(owner)
        stopped.append(("refresh", result))
        return result

    def stop(host):
        result = shutdown(host)
        stopped.append(("host", result))
        return result

    def fail_during_check(_owner, _target):
        raise AssertionError("interrupted snapshot check")

    monkeypatch.setattr(authority, "close", drain)
    monkeypatch.setattr(ActorHost, "shutdown", stop)
    if interrupt:
        monkeypatch.setattr(authority, "snapshot", fail_during_check)
        with pytest.raises(AssertionError, match="interrupted snapshot check"):
            exercise()
    else:
        exercise()
    assert stopped == [("refresh", True), ("host", True)]
