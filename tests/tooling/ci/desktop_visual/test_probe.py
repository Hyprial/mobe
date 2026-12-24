"""The WebDriver instrumented build must remain distinct from release packaging."""

import json
from pathlib import Path
import runpy
import subprocess
import sys

import yaml


ROOT = Path(__file__).resolve().parents[4]
TOOLS = ROOT / "scripts/ci/desktop_visual"
WORKFLOW = ROOT / ".github/workflows/desktop-visual.yml"


def test_schedule_is_hosted_only_and_only_uploads_visual_evidence():
    text = WORKFLOW.read_text()
    document = yaml.load(text, Loader=yaml.BaseLoader)
    assert set(document["on"]) == {"schedule", "workflow_dispatch"}
    assert len(document["on"]["schedule"]) == 1
    assert document["on"]["schedule"][0]["cron"].split()[2:] == ["*", "*", "*"]
    assert document["permissions"] == {"contents": "read"}
    assert "secrets." not in text and "self-hosted" not in text
    job, = document["jobs"].values()
    assert job["runs-on"] == "macos-15"
    actions = [step for step in job["steps"] if "uses" in step]
    for step in actions:
        digest = step["uses"].split("@")[1]
        assert len(digest) == 40 and int(digest, 16)
    upload, = [step for step in actions if step["uses"].startswith("actions/upload-artifact@")]
    assert upload["if"] == "always()"
    assert upload["with"]["if-no-files-found"] == "error"
    assert {line.split("/")[-1] for line in upload["with"]["path"].splitlines()} == {"*.png", "results.json"}


def test_plugin_and_mobile_fixture_only_enter_private_copy(tmp_path):
    prepare = runpy.run_path(str(TOOLS / "prepare.py"))["instrument"]
    app = prepare(ROOT, tmp_path / "copy")
    production = ROOT / "clients/native/src-tauri"
    for name in ("Cargo.toml", "Cargo.lock", "src/main.rs"):
        assert "wdio" not in (production / name).read_text()
    assert 'tauri-plugin-wdio-webdriver = "=1.5.1"' in (app / "Cargo.toml").read_text()
    source = (app / "src/main.rs").read_text()
    assert "tauri_plugin_wdio_webdriver::init()" in source
    assert "tauri_plugin_wdio::" not in source
    assert "MOBE_VISUAL_PHONE" in source
    assert (app / "tauri.conf.json").read_bytes() == (production / "tauri.conf.json").read_bytes()
    assert "connectedBridge" in (app / "src/phone.js").read_text()
    assert not (production / "src/phone.js").exists()


def test_refuse_to_instrument_checkout():
    prepare = runpy.run_path(str(TOOLS / "prepare.py"))["instrument"]
    import pytest

    with pytest.raises(ValueError):
        prepare(ROOT, ROOT / "clients/native/src-tauri")


def test_app_build_receives_the_repository_version(tmp_path, monkeypatch):
    commands = []
    real_run = subprocess.run

    def run(command, **options):
        commands.append([str(part) for part in command])
        if "desktop-version-config" in command:
            return real_run(command, **options)
        return subprocess.CompletedProcess(command, 0, stdout="test-source\n")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("PROBE_ENVIRONMENT", "github-hosted")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_SHA", "test-source")
    runpy.run_path(str(TOOLS / "prepare.py"))["build"]()

    command, = [command for command in commands if command[:3] == ["cargo", "tauri", "build"]]
    configs = [value for flag, value in zip(command, command[1:]) if flag == "--config"]
    versions = [json.loads(value)["version"] for value in configs if value.startswith("{")]
    release = (ROOT / "VERSION").read_text().strip()
    assert versions == [".".join(release.split(".")[:3])]


def test_release_workflows_do_not_instrument():
    for relative in (".github/workflows/package-clients.yml", ".github/workflows/mobile-guard.yml"):
        assert "desktop_visual" not in (ROOT / relative).read_text()
