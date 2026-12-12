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
