"""Require both recipients and the original named connection during the same browser session."""
from __future__ import annotations

import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def grant(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[4] / "contract/e2e/product"))
    monkeypatch.setenv("MOBE_NETWORK_ISOLATED", "1")
    return importlib.import_module("_grant_checks")


def test_repeated_probe_requires_new_echoes_from_all_three_mappings(grant, monkeypatch):
    markers = []
    calls = []

    def measure(port, marker):
        markers.append(marker)
        calls.append(port)
        return "echo"

    monkeypatch.setattr(grant, "probe_echo", measure)
    for _ in range(2):
        assert grant.mapped_access([1234, 2345, 3456]) == [True, True, True]
    assert calls == [1234, 2345, 3456] * 2
    assert len(set(markers)) == 6


@pytest.mark.parametrize("bad", [1234, 2345, 3456])
@pytest.mark.parametrize("observed", ["closed", "connect-refused", "connect-timeout", "connect-error", None])
def test_independent_access_on_cancellation_and_failed_revoke(grant, monkeypatch, bad, observed):
    ports = [1234, 2345, 3456]
    monkeypatch.setattr(grant, "probe_echo", lambda port, marker: observed if port == bad else "echo")
    assert grant.mapped_access(ports) == [p != bad for p in ports]


@pytest.mark.parametrize("excluded", ["closed", "echo", "connect-refused", "connect-timeout", None])
def test_read_only_member_needs_actual_denial_not_an_absent_mapping(grant, monkeypatch, excluded):
    monkeypatch.setattr(grant, "probe_echo", lambda port, _: "echo" if port == 1234 else excluded)
    assert grant.mapped_access([1234, 2345], directory=True) == [True, excluded == "closed"]


@pytest.mark.parametrize("ports", [
    [], [1234, 2345], [1234, 2345, 1234], [1234, 2345, 65536], [1234, 2345, 0],
    [1234, 2345, "3456"], [1234, 2345, True], [1234, 2345, 3456, 4567], None,
])
def test_incomplete_or_repeated_mapping_not_probed(grant, monkeypatch, ports):
    monkeypatch.setattr(grant, "probe_echo", lambda *_: pytest.fail("unexpected probe"))
    with pytest.raises(grant.Unavailable):
        grant.mapped_access(ports)


def test_requires_isolated_network(grant, monkeypatch):
    monkeypatch.delenv("MOBE_NETWORK_ISOLATED")
    monkeypatch.setattr(grant, "probe_echo", lambda *_: pytest.fail("unexpected probe"))
    with pytest.raises(grant.Unavailable):
        grant.mapped_access([1234, 2345, 3456])


@pytest.mark.parametrize("common,direct,listed,desktop", [
    ("reused", "reused", [], False),
    ("", "private", [], False),
    ("shared", None, [], False),
    (3, "private", [], False),
    ("shared", "  ", [], False),
    ("shared", "private", ["shared"], False),
    ("shared", "private", ["private", "private"], False),
    ("shared", "private", ["shared", "private"], True),
])
def test_bad_grant_identities_preserve_the_failed_step(grant, monkeypatch, common, direct, listed, desktop):
    scenario = importlib.import_module("revoke_grant")
    observed = []
    issued = iter((common, direct))

    def command(*args):
        assert args[:3] == ("org", "service", "grants")
        return {"granted": [{"grantId": key, "effective": True} for key in listed]}

    def available(_, device, key):
        assert isinstance(key, str) and key.strip()
        return {"effective": True, "grantId": key}

    def window(_, ports, keys):
        assert ports == [1, 2, 3] and keys == [common, direct]
        observed.append(keys)
        return {"action": "FAIL", "outcome": "BLOCKED", "recovery": "BLOCKED"}

    lab = SimpleNamespace(
        a=SimpleNamespace(command=command), b=object(), c=object(),
        bob_mapping_port=1, carol_mapping_port=2, phase_expose=lambda **kwargs: None,
        _grant=lambda *args, **kwargs: {"grant": {"grantId": next(issued)}},
        _device_target=lambda _: "c", _connect=lambda *args: 3,
    )
    monkeypatch.setattr(scenario, "probe_echo", lambda *_: "echo")
    monkeypatch.setattr(scenario, "available", available)
    monkeypatch.setattr(scenario, "window", window)
    checks = dict.fromkeys(("action", "outcome", "recovery"), "BLOCKED")
    scenario.run(lab, checks)
    assert checks == {"action": "FAIL", "outcome": "BLOCKED", "recovery": "BLOCKED"}
    assert observed == ([[common, direct]] if desktop else [])
