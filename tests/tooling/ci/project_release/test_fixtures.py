"""Project-release prerequisites for #3180 and #3181."""

import hashlib
from pathlib import Path
import subprocess

import pytest
import yaml

from scripts.ci.project_release import __main__ as cli, fixtures

ROOT = Path(__file__).resolve().parents[4]


def test_gateway_is_pinned_to_the_documented_macos_release():
    contract = (ROOT / "contract/identity/device-tools.md").read_text()
    assert f"/tags/v{fixtures.VERSION}" in contract
    for arch, (size, fingerprint) in fixtures.MAGPIE.items():
        assert f"| magpie-cli-darwin-{arch} | {size} | `{fingerprint}` |" in contract


def test_existing_wheel_can_also_build_the_test_relay():
    flow = yaml.load(
        (ROOT / ".github/workflows/project-release.yml").read_text(), Loader=yaml.BaseLoader
    )
    steps = flow["jobs"]["acceptance"]["steps"]
    setup, = (step for step in steps if step.get("with", {}).get("go-version-file"))
    assert setup["uses"].startswith("actions/setup-go@")
    assert setup["with"]["go-version-file"] == "sidecar/mobe-tailcat/go.mod"
    assert "steps.plan.outputs.build == 'false'" in setup["if"]
    for option in ("3180", "3181", "all"):
        assert option in setup["if"]
    assert "schedule" in setup["if"]
    install = next(step for step in steps if "project_release install" in step.get("run", ""))
    assert steps.index(setup) < steps.index(install)


@pytest.mark.parametrize("suite", ["all", "3180", "3181", "3182"])
def test_install_keeps_fixture_tools_out_of_the_batch(tmp_path, monkeypatch, suite):
    (tmp_path / "report").mkdir()
    path = tmp_path / "report/identity.json"
    info = {"suite": suite, "sha": "a" * 40, "track": "internal", "parts": {}}
    cli.save(path, info)
    installed = {"source": info["sha"], "file": "mobe.whl"}
    monkeypatch.setattr(cli.packages, "install", lambda *_: installed)
    monkeypatch.setattr(fixtures.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(fixtures.platform, "machine", lambda: "arm64")
    content = b"test binary"
    monkeypatch.setitem(fixtures.MAGPIE, "arm64", (len(content), hashlib.sha256(content).hexdigest()))
    commands = []

    def invoke(args, **kwargs):
        commands.append(args[0])
        if args[0] == "go":
            assert Path(kwargs["cwd"]) == ROOT / "sidecar/mobe-tailcat"
            assert "-mod=readonly" in args
            assert args[-1] == "./cmd/mobe-tailcat-labrelay"
            output = Path(args[args.index("-o") + 1])
        else:
            assert args[0] == "curl"
            expected = f"v{fixtures.VERSION}/magpie-cli-darwin-arm64"
            assert args[-1] == f"https://github.com/yetone/magpie-releases/releases/download/{expected}"
            assert args[args.index("--proto-redir") + 1] == "=https"
            assert args[args.index("--max-filesize") + 1] == str(len(content))
            output = Path(args[args.index("-o") + 1])
        output.write_bytes(content)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(fixtures.subprocess, "run", invoke)
    cli.install(tmp_path)
    result = cli.read(path)
    assert set(result) == {*info, "installed", "batch"}
    assert result["installed"] == installed
    assert result["suite"] == suite
    tools = tmp_path / "test-tools"
    if suite == "3182":
        assert not commands and not tools.exists()
        return
    assert commands == (["go"] if suite == "3181" else ["go", "curl"])
    assert (tools / "mobe-tailcat-labrelay").read_bytes() == content
    assert (tools / "magpie").exists() == (suite != "3181")
    assert not list((tmp_path / "report").glob("*magpie*"))
    for binary in tools.iterdir():
        assert binary.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("cause", ["bad-digest", "short", "offline", "missing-go"])
def test_an_unavailable_tool_cannot_be_used_or_discard_other_results(tmp_path, monkeypatch, cause):
    monkeypatch.setattr(fixtures.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(fixtures.platform, "machine", lambda: "arm64")
    monkeypatch.setitem(fixtures.MAGPIE, "arm64", (4, hashlib.sha256(b"good").hexdigest()))

    def invoke(args, **kwargs):
        output = Path(args[args.index("-o") + 1])
        if args[0] == "go":
            if cause == "missing-go":
                raise FileNotFoundError
            output.write_bytes(b"relay")
        elif cause == "offline":
            output.write_bytes(b"partial")
            raise subprocess.TimeoutExpired(args, 1)
        else:
            output.write_bytes(b"x" if cause == "short" else b"evil")
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(fixtures.subprocess, "run", invoke)
    fixtures.prepare(tmp_path, "3180")
    tools = tmp_path / "test-tools"
    assert {p.name for p in tools.iterdir()} == (
        set() if cause == "missing-go" else {"mobe-tailcat-labrelay"}
    )
