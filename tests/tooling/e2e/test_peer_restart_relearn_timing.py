"""Unit checks for E2E-024 peer-restart relearn timing bounds.

Decision record (S6 slice A5, 2026-12-22):
- Reads the product lease and retry defaults from ``default_transport_config()``
  instead of importing ``mobe.core.edge.adapters.transport.transport.zenoh.config``.
"""

from __future__ import annotations

import runpy
from pathlib import Path

import pytest

from tests.support.runtime.native_transport.sessions import default_transport_config


ROOT = Path(__file__).resolve().parents[3]
RUNNER = ROOT / "contract" / "e2e" / "run-peer-restart-relearn.py"


def test_relearn_bound_uses_the_product_lease_and_retry_defaults() -> None:
    scenario = runpy.run_path(str(RUNNER))
    defaults = default_transport_config()

    assert scenario["LEASE_MS"] == defaults.lease_ms
    assert scenario["CONNECT_RETRY_MAX_MS"] == defaults.connect_retry_max_ms
    assert scenario["STALE_THRESHOLD_SECONDS"] == (
        defaults.lease_ms + defaults.connect_retry_max_ms
    ) / 1_000


def test_outer_deadline_is_not_retried_as_a_transient_probe_failure():
    scenario = runpy.run_path(str(RUNNER))

    def expired():
        raise scenario["ScenarioTimeout"]("outer deadline")

    with pytest.raises(scenario["ScenarioTimeout"], match="outer deadline"):
        scenario["_wait"]("probe", expired, lambda _value: False, timeout=1)


def test_failed_probe_cannot_satisfy_a_truthy_success_predicate():
    scenario = runpy.run_path(str(RUNNER))

    def failed():
        raise AssertionError("temporarily unavailable")

    with pytest.raises(AssertionError, match="did not complete"):
        scenario["_wait"]("probe", failed, bool, timeout=0.01)


@pytest.mark.parametrize("field", [None, "serverPublic", "clientPublic", "owner", "deviceId", "address", "keyGeneration"])
def test_case_specific_a_directory_record_keeps_the_roster_identity(field):
    import json

    scenario = runpy.run_path(str(RUNNER))
    calls = []
    member = scenario["_LOCAL_MEMBER"]("case-owner", "orgfs-redial-a-case", "tc-e2e-unix:/tmp/proxy.sock")
    row = {
        "owner": "case-owner", "deviceId": "orgfs-redial-a-case",
        "serverPublic": "nodekey:" + "01" * 32, "clientPublic": "nodekey:" + "02" * 32,
        "address": "tc-e2e-unix:/tmp/private.sock", "keyGeneration": 1,
    }
    if field is not None:
        row[field] = "different"

    class Daemon:
        def command(self, *args, **_kwargs):
            calls.append(args)
            return {"ok": True, "text": json.dumps(row)}

    verify = scenario["verify_device"]
    if field is None:
        verify(Daemon(), "space", member, "tc-e2e-unix:/tmp/private.sock")
    else:
        with pytest.raises(AssertionError, match=field):
            verify(Daemon(), "space", member, "tc-e2e-unix:/tmp/private.sock")
    assert calls == [("org", "fs", "read", "space", "directory/devices/case-owner/orgfs-redial-a-case.json", "--wait", "0", "--json")]


@pytest.mark.parametrize("case", ["late", "absent", "denied", "true", "float"])
def test_live_device_publication_waits_only_for_missing_documents(monkeypatch, case):
    import json
    from types import SimpleNamespace

    scenario = runpy.run_path(str(RUNNER))
    verify = scenario["verify_device"]
    member = scenario["_LOCAL_MEMBER"]("case-owner", "orgfs-redial-a-case", "tc-e2e-unix:/tmp/private.sock")
    observed = []
    generation = {"true": True, "float": 1.0}.get(case, 1)
    row = {
        "deviceId": member["deviceId"], "owner": member["owner"],
        "serverPublic": member["serverPublic"], "clientPublic": member["masterPublic"],
        "address": member["address"], "keyGeneration": generation,
    }
    now = [0.0]

    def delay(seconds):
        now[0] += seconds

    clock = SimpleNamespace(monotonic=lambda: now[0], sleep=delay)
    monkeypatch.setitem(verify.__globals__, "time", clock)

    class Daemon:
        def command(self, *args, **kwargs):
            observed.append((args, kwargs))
            if case == "absent" or (case == "late" and len(observed) == 1):
                return {"ok": False, "code": "unknown-doc"}
            if case == "denied":
                return {"ok": False, "code": "FORBIDDEN"}
            return {"ok": True, "text": json.dumps(row)}

    if case == "late":
        verify(Daemon(), "space", member, row["address"])
        assert len(observed) == 2
    elif case == "absent":
        with pytest.raises(AssertionError, match="not published"):
            verify(Daemon(), "space", member, row["address"])
        assert 1 < len(observed) <= 60
        assert 0 < now[0] <= 10
    else:
        with pytest.raises(AssertionError, match="FORBIDDEN" if case == "denied" else "keyGeneration"):
            verify(Daemon(), "space", member, row["address"])
        assert len(observed) == 1
    for args, kwargs in observed:
        assert args[2] == "read"
        assert kwargs["exits"] == (0, 1)
        assert 0 < kwargs["timeout"] <= 10
