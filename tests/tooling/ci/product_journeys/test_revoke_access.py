"""Require both recipients and the original named connection during the same browser session."""
from __future__ import annotations

import importlib
import json
import runpy
import subprocess
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def grant(monkeypatch):
    e2e = Path(__file__).resolve().parents[4] / "contract/e2e"
    monkeypatch.syspath_prepend(str(e2e))
    monkeypatch.syspath_prepend(str(e2e / "product"))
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


AFTER_WINDOW = {
    "failed-received-nonobject": ("PFP", []),
    "recovery-failed-received-nonobject": ("PBF", []),
    "received-nonobject": ("PBP", []),
    "first-list-timeout": ("PBP", []),
    "window-failed-list-timeout": ("PFP", []),
    "recovery-failed-list-timeout": ("PBF", []),
    "control-timeout": ("PFP", ["common"]),
    "confirmed-active": ("PFP", ["common", "direct"]),
    "confirmed-active-unknown": ("PFP", ["common"]),
    "duplicated-shared": ("PFP", []),
    "replaced-shared": ("PFP", []),
    "named-after-list-error": ("PFP", []),
    "control-failed-timeout": ("PFP", ["common"]),
    "missing-id": ("PFP", []),
    "missing-row": ("PFP", []),
    "bad-active": ("PFP", []),
    "duplicate-row": ("PFP", []),
    "changed-row": ("PFP", []),
    "invalid-shared": ("PFP", []),
    "invalid-both": ("PFP", []),
    "invalid-list": ("PFP", []),
    "no-list": ("PFP", []),
    "continued-echo": ("PFP", []),
    "echo-then-timeout": ("PFP", []),
    "all-probes-timeout": ("PBP", []),
    "revoked-then-closed": ("PBP", ["direct"]),
    "remaining-closed": ("PFP", []),
    "remaining-timeout": ("PBP", []),
    "last-echo": ("PFP", ["direct"]),
    "last-timeout": ("PBP", ["direct"]),
    "named-closed": ("PBP", ["direct"]),
    "named-refused": ("PBP", ["direct"]),
    "named-echo": ("PFP", []),
    "named-no-reply": ("PBP", []),
    "named-connect-timeout": ("PBP", []),
    "named-error": ("PBP", []),
    "named-wrong-echo": ("PBP", []),
    "failed-named-no-reply": ("PFP", []),
    "late-lookup-timeout": ("PBP", []),
    "final-revoke-timeout": ("PBP", ["direct"]),
}


@pytest.mark.parametrize("issue", [
    *((mode, None) for mode in AFTER_WINDOW),
    *[(stage, value) for stage in ("team-grant", "direct-grant")
      for value in (None, {}, {"grantId": None}, {"grantId": 1}, {"grantId": " "}, {"grantId": "sg.invalid"})],
    ("duplicate", "shared-b"), ("duplicate", "shared-c"), ("duplicate", "direct-c"),
    ("repeat", None), ("unavailable", None), ("timeout", None), ("control", None),
    ("late-duplicate", None), ("read-timeout", None), ("late-timeout", None),
    ("missing-team", None), ("duplicated-team", None), ("missing-direct", None), ("duplicated-direct", None),
])
def test_received_identities_at_the_product_report_boundary(grant, monkeypatch, tmp_path, issue):
    from scripts.ci.project_release import catalog, execute

    members = importlib.import_module("_local_members")
    fixture = importlib.import_module("_service_grant_fixture")
    scenario = importlib.import_module("_service_grant_scenario")
    case, = (row for row in catalog.load("3180") if row.code == "F20.05")
    mode, value = issue
    common, direct = ("sg." + letter * 26 for letter in "ab")
    lab = scenario.Scenario(tmp_path, tmp_path / "test-cli", "", {}, None)
    lab.devices = {key: SimpleNamespace(owner="test-" + key, device_id=key) for key in "abc"}
    lab.bob_mapping_port, lab.carol_mapping_port = 1, 2
    lab.phase_expose = lambda **kwargs: None
    revoked = []
    opened = []
    issued = []
    attempts = []
    probes = []
    final_probes = []
    rechecks = []
    still_shared = mode in {
        "control-timeout", "control-failed-timeout", "invalid-both", "confirmed-active",
        "confirmed-active-unknown", "duplicated-shared", "replaced-shared",
    }

    ticks = iter(range(0, 1600, 50))
    expired = SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda _seconds: None)

    def join():
        if mode == "unavailable":
            raise members.Unavailable("environment unavailable")
        return nullcontext(lab)

    def request(method, params):
        if method == "org.use":
            return {"current": members.ORG}
        assert method == "org.list"
        return {"orgs": [{"org": members.ORG, "current": True}]}

    def cli(args, env):
        role = env["MOBE_NODE_ID"]
        command = args[3]
        if command == "grant":
            if mode == "timeout":
                raise subprocess.TimeoutExpired(args, 45)
            name = args[args.index("--name") + 1]
            issued.append(name)
            key = common if name == "team-grant" or mode == "repeat" else direct
            return {"grant": value if mode == name else {"grantId": key}}
        if command == "connect":
            return {"service": {"localPort": 3, "state": "listening"}}
        if command == "revoke":
            attempts.append(args[4])
            if mode in {"control-timeout", "control-failed-timeout", "final-revoke-timeout"}:
                raise subprocess.TimeoutExpired(args, 30)
            revoked.append(args[4])
            return {"revoked": True}
        assert command == "grants"
        origin = {"org": members.ORG, "grantor": "test-a", "effective": True}
        rows = [dict(origin, grantId=common)]
        if len(issued) == 2:
            rows.append(dict(origin, grantId=direct))
        if role == "a":
            if mode in {"duplicated-team", "duplicated-direct", "missing-team", "missing-direct"}:
                item = rows[0 if mode.endswith("-team") else 1]
                if mode.startswith("missing-"):
                    rows.remove(item)
                else:
                    rows.append(item)
            granted = [row for row in rows if row["grantId"] not in revoked]
            if opened:
                rechecks.append(role)
                if len(rechecks) == 2 and mode == "late-lookup-timeout":
                    raise subprocess.TimeoutExpired(args, 30)
                if len(rechecks) == 2 and mode == "named-after-list-error":
                    del granted[0]["grantId"]
                if len(rechecks) == 1:
                    if mode == "duplicated-shared":
                        granted.append(dict(granted[0]))
                    if mode == "replaced-shared":
                        granted[0]["recipient"] = "replacement"
                    if mode.endswith("list-timeout"):
                        raise subprocess.TimeoutExpired(args, 30)
                    if mode in {"missing-id", "invalid-both"}:
                        del granted[-1]["grantId"]
                    if mode == "missing-row":
                        granted.clear()
                    if mode == "bad-active":
                        granted[0]["effective"] = False
                    if mode == "duplicate-row":
                        granted.append(dict(granted[0]))
                    if mode == "changed-row":
                        granted[0]["recipient"] = "replacement"
                    if mode == "invalid-shared":
                        granted.append({"grantId": common})
                    if mode == "invalid-list":
                        return {"granted": [None]}
                    if mode == "no-list":
                        return {}
            return {"granted": granted}
        if mode == "late-duplicate" and revoked:
            rows.append(rows[-1].copy())
        if mode == "duplicate" and value == ("shared-" if len(issued) == 1 else "direct-") + role:
            rows.append(rows[-1].copy())
        rows.extend((dict(rows[-1], org="other"), dict(rows[-1], grantor="other")))
        if opened and mode.endswith("received-nonobject"):
            assert role == "c" and revoked == [common]
            rows.append(None)
        return {"received": rows}

    def process(args, *, env, **kwargs):
        if args[1] == case.test:
            with monkeypatch.context() as local:
                for key in ("MOBE_PRODUCT_RESULTS", "MOBE_PRODUCT_REQUEST"):
                    local.setenv(key, env[key])
                try:
                    runpy.run_path(str(catalog.ROOT / case.test), run_name="__main__")
                except (members.Unavailable, scenario.ScenarioFailure, ValueError):
                    return subprocess.CompletedProcess(args, 1)
            return subprocess.CompletedProcess(args, 0)
        if args[0] == "node":
            opened.append(json.loads(env["MOBE_TEST_GRANT_IDS"]))
            if not still_shared:
                revoked.append(common)
            if mode in AFTER_WINDOW:
                clock = iter(range(0, 5000, 5))
                fake = SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda _: None)
                monkeypatch.setitem(scenario.TAILCAT["_wait"].__globals__, "time", fake)
            if mode == "late-timeout":
                monkeypatch.setitem(scenario.TAILCAT["_wait"].__globals__, "time", expired)
            facts = dict.fromkeys(case.checks, "PASS")
            if mode in {
                "window-failed-list-timeout", "control-failed-timeout", "failed-named-no-reply",
                "failed-received-nonobject",
            }:
                facts["outcome"] = "FAIL"
            if mode in {"recovery-failed-list-timeout", "recovery-failed-received-nonobject"}:
                facts["recovery"] = "FAIL"
            return subprocess.CompletedProcess(args, 0, json.dumps(facts), "")
        assert args[:3] == [str(lab.a.executable), "org", "service"]
        return subprocess.CompletedProcess(args, 0, json.dumps({"ok": True, **cli(args, env)}))

    def echo(port, marker):
        if opened:
            probes.append((port, marker))
            if direct in revoked:
                final_probes.append((port, marker))
            if port == 1 and mode in {"continued-echo", "all-probes-timeout", "echo-then-timeout", "revoked-then-closed"}:
                if mode == "all-probes-timeout" or mode == "echo-then-timeout" and len(probes) > 1:
                    return "connect-timeout"
                return "closed" if mode == "revoked-then-closed" and len(probes) > 1 else "echo"
            if port == 2 and direct in revoked and mode.startswith("last-"):
                return "echo" if mode == "last-echo" else "echo-timeout"
            if port == 2 and mode.startswith("remaining-"):
                return "closed" if mode == "remaining-closed" else "connect-timeout"
            if port == 3:
                return {
                    "named-refused": "connect-refused", "named-echo": "echo", "named-no-reply": "echo-timeout",
                    "named-connect-timeout": "connect-timeout", "named-error": "connect-error",
                    "named-wrong-echo": "wrong-echo", "failed-named-no-reply": "echo-timeout",
                    "confirmed-active-unknown": "echo-timeout",
                }.get(mode, "closed")
        return "closed" if (direct if port == 2 else common) in revoked else "echo"

    monkeypatch.setattr(members, "members", join)
    monkeypatch.setattr(fixture, "probe_echo", echo)
    monkeypatch.setattr(lab.a, "request", request)
    monkeypatch.setattr(lab.b, "request", request)
    if mode == "read-timeout":
        monkeypatch.setitem(scenario.TAILCAT["_wait"].__globals__, "time", expired)
    monkeypatch.setattr(subprocess, "run", process)
    result = execute.run_file(case.test, [case], "a" * 40, "b" * 64, tmp_path)[case.code]
    if mode in AFTER_WINDOW:
        codes, actions = AFTER_WINDOW[mode]
        values = {"P": "PASS", "B": "BLOCKED", "F": "FAIL"}
        checks = {step: values[code] for step, code in zip(case.checks, codes, strict=True)}
        assert result == {"status": "FAIL" if "F" in codes else "BLOCKED", "checks": checks}
        assert opened == [[common, direct]]
        assert attempts == [{"common": common, "direct": direct}[key] for key in actions]
        if mode.endswith("list-timeout") or mode in {
            "duplicated-shared", "replaced-shared", "invalid-both", "control-timeout", "control-failed-timeout",
            "missing-id", "missing-row", "bad-active", "duplicate-row", "changed-row",
            "invalid-shared", "invalid-list", "no-list",
        }:
            assert len(rechecks) == 1 and not probes
        if mode in {"continued-echo", "all-probes-timeout", "echo-then-timeout"}:
            assert len(probes) >= 2 and {port for port, _ in probes} == {1}
            assert len(set(probes)) == len(probes)
        if mode in {"last-echo", "last-timeout"}:
            assert revoked == [common, direct]
            assert len(final_probes) >= 3
            assert final_probes[0][0] == 1
            assert all(port == 2 for port, _ in final_probes[1:])
            assert len({marker for _, marker in probes}) == len(probes)
        if "named-" in mode:
            assert [port for port, _ in probes].count(3) == 1
        return
    if mode == "control":
        assert result == {"status": "BLOCKED", "checks": dict(action="PASS", outcome="BLOCKED", recovery="PASS")}
        assert opened == [[common, direct]] and revoked == [common, direct]
        return
    if mode in {"late-duplicate", "late-timeout"}:
        assert opened == [[common, direct]] and revoked == [common]
        outcome = "FAIL" if mode == "late-duplicate" else "BLOCKED"
        assert result == {"status": outcome, "checks": dict(action="PASS", outcome=outcome, recovery="PASS")}
        return
    assert not opened and not revoked
    if mode in {"unavailable", "timeout", "read-timeout"}:
        assert result["status"] == "BLOCKED"
    else:
        assert result == {"status": "FAIL", "checks": dict(action="FAIL", outcome="BLOCKED", recovery="BLOCKED")}
