"""Project-release prerequisites for the supported product journeys."""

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
    for option in ("3176", "3177", "3180", "3181", "all"):
        assert option in setup["if"]
    assert "schedule" in setup["if"]
    install = next(step for step in steps if "project_release install" in step.get("run", ""))
    assert steps.index(setup) < steps.index(install)


@pytest.mark.parametrize(
    "suite", ["all", "3175", "3176", "3177", "3178", "3179", "3180", "3181", "3182"]
)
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
    monkeypatch.setenv("GH_TOKEN", "private")
    monkeypatch.setenv("MOBE_E2E_HC", "/not-a-test-binary")
    commands = []

    def invoke(args, **kwargs):
        if args[0] == str(ROOT / ".venv/bin/python"):
            commands.append("hc")
            assert "-I" in args and "ensure_pinned_hc_installed" in " ".join(args)
            assert not {"GH_TOKEN", "MOBE_E2E_HC"}.intersection(kwargs["env"])
            home = Path(kwargs["env"]["HOME"])
            assert home.is_relative_to(tmp_path / "test-tools")
            (home / "hc").write_bytes(content)
            return subprocess.CompletedProcess(args, 0)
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
    expected = []
    if suite in {"all", "3175", "3178", "3179", "3180"}:
        expected.append("hc")
    if suite in {"all", "3176", "3177", "3180", "3181"}:
        expected.append("go")
        assert (tools / "mobe-tailcat-labrelay").read_bytes() == content
    if suite in {"all", "3175", "3180"}:
        expected.append("curl")
    assert commands == expected
    assert (tools / "hc").exists() == ("hc" in expected)
    assert (tools / "magpie").exists() == ("curl" in expected)
    assert not list((tmp_path / "report").glob("*magpie*"))
    for binary in tools.iterdir():
        assert binary.stat().st_mode & 0o777 == 0o700


def _prepared_hc(path):
    path.write_bytes(b"verified fixture")
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("cause", ["bad-digest", "short", "offline", "missing-go"])
def test_an_unavailable_tool_cannot_be_used_or_discard_other_results(tmp_path, monkeypatch, cause):
    monkeypatch.setattr(fixtures, "_hc", _prepared_hc)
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
        {"hc"} if cause == "missing-go" else {"hc", "mobe-tailcat-labrelay"}
    )


@pytest.mark.parametrize("arch,asset", [("arm64", 917189382), ("x86_64", 917189384)])
def test_gateway_continues_an_interrupted_release_asset_without_credentials(tmp_path, monkeypatch, arch, asset):
    content = b"complete"
    expected = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(fixtures.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(fixtures.platform, "machine", lambda: arch)
    monkeypatch.setitem(fixtures.MAGPIE, "amd64" if arch == "x86_64" else arch, (len(content), expected))
    target = tmp_path / "gateway"
    sizes = []

    def download(args, **kwargs):
        assert args[:2] == ["curl", "-q"]
        assert args[args.index("--max-filesize") + 1] == str(len(content))
        for option in ("--proto", "--proto-redir"):
            assert args[args.index(option) + 1] == "=https"
        assert not any("authorization" in value.lower() for value in args)
        assert kwargs["check"] and kwargs["stdin"] == subprocess.DEVNULL
        sizes.append(target.stat().st_size if target.exists() else 0)
        if len(sizes) == 1:
            assert args[-1].startswith("https://github.com/yetone/magpie-releases/releases/download/")
            target.write_bytes(content[:2])
            raise subprocess.CalledProcessError(28, args)
        assert args[-1] == f"https://api.github.com/repos/yetone/magpie-releases/releases/assets/{asset}"
        assert args[args.index("--continue-at") + 1] == "-"
        assert "Accept: application/octet-stream" in args
        with target.open("ab") as stream:
            if len(sizes) == 2:
                stream.write(content[2:5])
                raise subprocess.CalledProcessError(18, args)
            stream.write(content[5:])

    monkeypatch.setattr(fixtures.subprocess, "run", download)
    assert fixtures._magpie(target) == expected
    assert sizes == [0, 2, 5]
    assert target.read_bytes() == content


@pytest.mark.parametrize("cause", ["stalled", "bad-resume", "over-limit", "certificate", "slow"])
def test_gateway_does_not_install_invalid_retries(tmp_path, monkeypatch, cause):
    monkeypatch.setattr(fixtures, "_hc", _prepared_hc)
    monkeypatch.setattr(fixtures.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(fixtures.platform, "machine", lambda: "arm64")
    monkeypatch.setitem(fixtures.MAGPIE, "arm64", (4, hashlib.sha256(b"good").hexdigest()))
    if cause == "slow":
        monkeypatch.setitem(fixtures.MAGPIE, "arm64", (8, hashlib.sha256(b"complete").hexdigest()))
    calls = []

    def download(args, **kwargs):
        candidate = Path(args[args.index("-o") + 1])
        if args[0] == "go":
            candidate.write_bytes(b"relay")
            return
        calls.append(args[-1])
        if cause == "slow":
            assert len(calls) <= 5
            candidate.write_bytes(b"complete"[:len(calls)])
            raise subprocess.CalledProcessError(28, args)
        if cause == "certificate":
            raise subprocess.CalledProcessError(60, args)
        if cause == "over-limit":
            candidate.write_bytes(b"oversized")
            raise subprocess.CalledProcessError(63, args)
        if len(calls) == 1:
            candidate.write_bytes(b"go")
        elif cause == "bad-resume":
            candidate.write_bytes(b"gone")
            return
        raise subprocess.CalledProcessError(28, args)

    monkeypatch.setattr(fixtures.subprocess, "run", download)
    fixtures.prepare(tmp_path, "3180")
    assert {item.name for item in (tmp_path / "test-tools").iterdir()} == {"hc", "mobe-tailcat-labrelay"}
    assert len(calls) == {"stalled": 3, "bad-resume": 2, "over-limit": 1, "certificate": 1, "slow": 5}[cause]
