"""Hosted window checks cannot promote an inaccessible or unrelated window."""

import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[4]
TOOLS = ROOT / "scripts/verify/dmg_visual"


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(TOOLS))
    spec = importlib.util.spec_from_file_location("visual_probe", TOOLS / "probe.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_denied_capture_preserves_the_error_without_a_pass(probe, monkeypatch, tmp_path):
    denied = "could not create image from display"
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[1] == "window":
            return SimpleNamespace(stdout=json.dumps({"ownerPID": 17, "windowID": 21}))
        return SimpleNamespace(returncode=1, stdout="", stderr=denied)

    monkeypatch.setattr(probe, "command", run)
    step = {}
    probe.screenshot("helper", SimpleNamespace(pid=17, poll=lambda: None), tmp_path, "old", step)
    assert calls[-1][1:4] == ["-x", "-o", "-l21"]
    assert step["visual"]["error"] == denied
    assert step["visual"]["status"] == "BLOCKED"
    assert not list(tmp_path.iterdir())


def test_foreign_window_is_rejected(probe, monkeypatch, tmp_path):
    def run(args, **kwargs):
        assert args[1] == "window"
        return SimpleNamespace(stdout=json.dumps({"ownerPID": 16, "windowID": 21}))

    monkeypatch.setattr(probe, "command", run)
    with pytest.raises(probe.Invalid, match="owner"):
        probe.screenshot("helper", SimpleNamespace(pid=17, poll=lambda: None), tmp_path, "fresh", {})


def test_hash_names_the_exact_capture(probe, monkeypatch, tmp_path):
    def run(args, **kwargs):
        if args[1] == "window":
            return SimpleNamespace(stdout=json.dumps({"ownerPID": 17, "windowID": 21}))
        if args[1] == "inspect":
            return SimpleNamespace(returncode=0, stdout=json.dumps({"installError": True}))
        args[-1].write_bytes(b"test bytes")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(probe, "command", run)
    step = {}
    probe.screenshot("helper", SimpleNamespace(pid=17, poll=lambda: None), tmp_path, "old", step)
    assert step["visual"]["sha256"] == hashlib.sha256(b"test bytes").hexdigest()
    assert step["visual"]["status"] == "PASS"


def test_phases_are_sanitized(probe, tmp_path):
    p = tmp_path / "daemon.jsonl"
    p.write_text('{"event":"daemon.start.begin","phase":"initializing","raw":"sensitive"}\n')
    assert probe.diagnostics.log_evidence(p)["events"] == [{"event": "daemon.start.begin", "phase": "initializing"}]


def test_network_denial_covers_both_families_and_preserves_loopback(probe):
    rules = probe.offline.RULES.splitlines()
    assert rules == [
        "pass quick on lo0 all",
        "block return out quick on ! lo0 inet all",
        "block return out quick on ! lo0 inet6 all",
    ]
    assert {"pypi.org", "files.pythonhosted.org", "astral.sh", "github.com", "www.python.org"} <= set(probe.offline.HOSTS)
    assert "sandbox-exec" not in (TOOLS / "probe.py").read_text()


def test_external_success_invalidates_offline_evidence(probe, monkeypatch):
    monkeypatch.setattr(probe.offline, "measure", lambda tests: [{"curl": 0, "http": "200"}])
    monkeypatch.setattr(probe.offline, "loopback", lambda: True)
    with pytest.raises(RuntimeError, match="external response"):
        probe.offline.prove([], {}, "beforeApp")


def test_restore_on_launch_exception(probe, monkeypatch, tmp_path):
    module = probe.offline
    monkeypatch.setattr(module, "anchor", lambda: "com.apple/test")
    monkeypatch.setattr(module, "HOSTS", ("example.com",))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setattr(module, "endpoints", lambda: [("example.com", 4, "")])
    monkeypatch.setattr(module, "measure", lambda tests: [{"host": "example.com", "curl": 0, "http": "200"}])
    monkeypatch.setattr(module, "loopback", lambda: True)
    monkeypatch.setattr(module, "prove", lambda *args: None)
    calls = []
    active = False
    def fake_pf(*args, **kwargs):
        nonlocal active
        calls.append(args)
        if args == ("-e",):
            active = True
        if args == ("-d",):
            active = False
        if args == ("-s", "rules"):
            return 'anchor "com.apple/*"'
        if args[-2:] == ("-s", "rules"):
            return module.RULES if active else ""
        return ""

    monkeypatch.setattr(module, "pf", fake_pf)
    monkeypatch.setattr(module, "enabled", lambda: active)
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **kw:
                        SimpleNamespace(terminate=lambda: None, wait=lambda timeout: None))
    with pytest.raises(ValueError, match="launch"):
        with module.offline({}):
            assert active
            raise ValueError("launch")
    assert not active and not (tmp_path / "pf-state.json").exists()
    assert ("-a", "com.apple/test", "-F", "rules") in calls
    assert all("-F" not in args or args[:2] == ("-a", "com.apple/test") for args in calls)


@pytest.mark.parametrize("codes, expected", [([0, 0, 113], True), ([5], False), ([113], True)])
def test_service_absence_needs_a_confirmed_unload(probe, monkeypatch, codes, expected):
    responses = iter(codes)
    monkeypatch.setattr(probe, "launchctl", lambda *args: SimpleNamespace(returncode=next(responses)))
    monkeypatch.setattr(probe.time, "sleep", lambda delay: None)
    observations = {}
    assert probe.service_absent("test", observations) is expected
    assert observations["launchdExit"] == codes[-1]
    assert observations["polls"] == len(codes)
