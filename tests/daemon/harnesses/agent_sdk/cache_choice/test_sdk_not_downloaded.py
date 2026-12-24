"""A start that reaches its limit without the SDK says so and gives the download command (#2237).

The starts run the real launcher, actor and uv against a loopback index. Only
the 60 s limit is shortened. Four cases that look alike stay ordinary timeouts
with the retry they had: the check runs out of time, the check fails, the SDK
was not to be downloaded, and the SDK is complete but the program hangs.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

import mobe.core.edge.adapters.harness.agent_sdk as agent_sdk
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate, recorded_codex_versions
from mobe.core.app.processes.supervisor import ManagedHarnessRuntime
from mobe.core.edge.adapters.harness.agent_sdk import ClaudeAgentSdkProcess, sdk_cache
from mobe.core.runtime.harness.actor.behaviors import process_events
from mobe.core.runtime.harness.runtime import launcher as launcher_module
from mobe.core.runtime.ports.interface import SdkNotDownloadedError, whitelist_replacement_environment
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.harnesses.agent_sdk.cache_choice.support import Index, Rig, write_wheel
from tests.support.actor_hosts import module_actor_host_registry

_LIMIT = 6.0
_HANGING_SDK = """
import time
time.sleep(60)
"""

posix = pytest.mark.skipif(os.name == "nt", reason="uses a POSIX shell")


@pytest.fixture
def make_rig(tmp_path: Path):
    indexes: list[Index] = []

    def make(**wheel: object) -> Rig:
        root = tmp_path / "it's a dir"
        root.mkdir()
        indexes.append(Index(write_wheel(root, **wheel)))
        return Rig(root, indexes[-1])

    yield make
    for index in indexes:
        index.close()


def _start_to_the_limit(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, *, uv: str | None = None
) -> tuple[BaseException, dict[str, object]]:
    monkeypatch.setattr(launcher_module, "START_TIMEOUT_SECONDS_DEFAULT", _LIMIT)
    monkeypatch.setattr(process_events, "START_TIMEOUT_SECONDS_DEFAULT", _LIMIT)
    monkeypatch.setattr(
        agent_sdk, "create_claude_sdk_client",
        lambda spec, **options: rig.client(uv=uv, process_group=options["process_group"]),
    )
    launcher = launcher_module.HarnessLauncher(
        agent_sdk_factory=lambda spec: ClaudeAgentSdkProcess(
            spec, env=rig.environment("a1"), actor_host_fallback=module_actor_host_registry
        ),
        actor_host_fallback=module_actor_host_registry,
        python_delivery_gate=python_worker_delivery_gate,
        recorded_codex_versions=recorded_codex_versions,
    )
    runtime = ManagedHarnessRuntime(
        launcher, start_timeout_seconds=_LIMIT, failure_budget=3, restart_backoff_seconds=60.0
    )
    try:
        with pytest.raises((RuntimeError, TimeoutError)) as failure:
            runtime.start(HarnessLaunchSpec("claude", "a1", True, cwd=str(rig.root)))
        return failure.value, runtime.status()[0]
    finally:
        rig.index.released.set()
        runtime.stop()


def _write_uv_config(root: Path, text: str) -> Path:
    config = root / "uv" / "uv.toml"
    config.parent.mkdir(parents=True)
    config.write_text(text, encoding="utf-8")
    return config


def _uv_with_system_config(rig: Rig, config_dir: Path) -> str:
    """Redirect uv's system lookup to a fixture so it never reads /etc."""
    uv = rig.root / "test uv"
    uv.write_text(
        f"#!/bin/sh\nXDG_CONFIG_DIRS={shlex.quote(str(config_dir))} exec {shlex.quote(rig.uv)} \"$@\"\n",
        encoding="utf-8",
    )
    uv.chmod(0o755)
    return str(uv)


def _run_hint(rig: Rig, line: str, env: dict[str, str]) -> None:
    ran = subprocess.run(["/bin/sh", "-c", line], cwd=rig.root, env=env, capture_output=True, timeout=60)
    assert ran.returncode == 0, ran.stderr


def _probe_shared_worker(rig: Rig, uv: str, *, use_default_index: bool) -> None:
    client = rig.client("a2", uv=uv)
    env = client._env
    if not use_default_index:
        env.pop("UV_DEFAULT_INDEX")
    shared = dict(sdk_cache.offline_commands(client.command))["shared"]
    ran = subprocess.run([*shared, "--probe"], cwd=rig.root, env=env, capture_output=True, timeout=60)
    assert ran.returncode == 0, ran.stderr
    assert json.loads(ran.stdout)["type"] == "probe"


@posix
def test_the_command_from_a_failed_start_makes_the_next_start_work(
    make_rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = make_rig()
    system = tmp_path / "empty system config"
    _write_uv_config(system, "")
    uv = _uv_with_system_config(rig, system)
    monkeypatch.setattr(sdk_cache, "_POSIX_UV_CONFIG_FILES", (tmp_path / "absent.toml",), raising=False)
    monkeypatch.setenv("XDG_CONFIG_DIRS", str(tmp_path / "terminal system config"))
    assert "XDG_CONFIG_DIRS" not in rig.client(uv=uv)._env
    user_env = rig.environment("user")
    with_mirror = Path(user_env["XDG_CONFIG_HOME"])
    mirror = Index(write_wheel(tmp_path))
    try:
        _write_uv_config(with_mirror, f'[[index]]\nurl = "{mirror.url}"\n')
        rig.index.hold.set()

        error, row = _start_to_the_limit(rig, monkeypatch, uv=uv)

        said, line = str(error).split("\n")
        assert said == (
            "Claude SDK 没下完，所以这个 Agent 没有启动。请先在终端运行下面的命令（需要联网），"
            "命令完成后再启动这个 Agent："
        )
        assert error.code == "HARNESS_START_FAILED"
        assert row["state"] == "failed"
        real = rig.client(uv=uv).command
        assert str(rig.shared) in real and "'" in str(rig.shared) and " " in str(rig.shared)

        rig.index.hold.clear()
        _run_hint(rig, line, user_env)
        assert mirror.requests == []
        assert not sdk_cache.sdk_is_missing(real, rig.environment("a2"))
        _probe_shared_worker(rig, uv, use_default_index=True)
        assert shlex.split(line) == [real[0], "--no-config", *real[1:-1], "--version"]
    finally:
        mirror.close()


@posix
@pytest.mark.parametrize("prefer_xdg", [True, False])
def test_the_command_pins_the_workers_system_config(
    make_rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, prefer_xdg: bool
) -> None:
    rig = make_rig()
    xdg_root = tmp_path / "system xdg"
    etc_root = tmp_path / "system's etc"
    uv = _uv_with_system_config(rig, xdg_root if prefer_xdg else etc_root)
    mirror = Index(write_wheel(tmp_path))
    try:
        system = _write_uv_config(xdg_root if prefer_xdg else etc_root, f'[[index]]\nurl = "{rig.index.url}"\ndefault = true\n')
        if prefer_xdg:
            _write_uv_config(etc_root, f'[[index]]\nurl = "{mirror.url}"\ndefault = true\n')
        monkeypatch.setattr(
            sdk_cache, "_POSIX_UV_CONFIG_FILES",
            (xdg_root / "uv" / "uv.toml", etc_root / "uv" / "uv.toml"), raising=False,
        )
        user_env = rig.environment("user")
        user_env.pop("UV_DEFAULT_INDEX")
        _write_uv_config(Path(user_env["XDG_CONFIG_HOME"]), f'[[index]]\nurl = "{mirror.url}"\ndefault = true\n')
        real = rig.client(uv=uv).command

        _, line = sdk_cache.sdk_not_downloaded_text(real, windows=False).split("\n")
        _run_hint(rig, line, user_env)

        assert mirror.requests == []
        assert rig.index.downloads == 1
        _probe_shared_worker(rig, uv, use_default_index=False)
        assert shlex.split(line) == [real[0], "--config-file", str(system), *real[1:-1], "--version"]
    finally:
        mirror.close()


@pytest.mark.parametrize("config", [("--no-config",), ("--config-file", "my config.toml"), ("--config-file=my config.toml",)])
def test_an_explicit_uv_config_option_is_preserved(config: tuple[str, ...]) -> None:
    command = ("uv", *config, "run", "--with", "sdk==1", "python", "w.py")
    _, line = sdk_cache.sdk_not_downloaded_text(command, windows=False).split("\n")
    assert shlex.split(line) == [*command[:-1], "--version"]


def _uv(rig: Rig, offline_version: str) -> str:
    """A uv that does ``offline_version`` when asked offline for the version, and else is the real one."""

    script = rig.root / "uv"
    script.write_text(
        f'#!/bin/sh\ncase " $* " in *" --offline "*" --version "*) {offline_version};; esac\nexec "$UV_REAL" "$@"\n'
        .replace('"$UV_REAL"', shlex.quote(rig.uv)),
        encoding="utf-8",
    )
    script.chmod(0o755)
    return str(script)


@posix
@pytest.mark.parametrize("case", ["check-times-out", "check-fails", "not-from-network", "complete-but-hanging"])
def test_what_is_not_confirmed_stays_an_ordinary_timeout_with_its_retry(
    make_rig, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    rig = make_rig(source=_HANGING_SDK) if case in ("not-from-network", "complete-but-hanging") else make_rig()
    uv = None
    if case == "check-times-out":
        rig.index.hold.set()
        uv = _uv(rig, "exec sleep 30")
    elif case == "check-fails":
        rig.index.hold.set()
        uv = _uv(rig, "exit 2")
    elif case == "not-from-network":
        real = rig.client().command
        subprocess.run([*real[:-1], "--version"], env=rig.environment("a1"), check=True, timeout=60)
    checked: list[bool] = []
    check = agent_sdk.sdk_is_missing

    def record(*args: object) -> bool:
        checked.append(check(*args))
        return checked[-1]

    monkeypatch.setattr(agent_sdk, "sdk_is_missing", record)

    error, row = _start_to_the_limit(rig, monkeypatch, uv=uv)

    assert isinstance(error, TimeoutError), repr(error)
    assert "SDK" not in str(error)
    assert row["state"] == "retrying"
    assert rig.log.sources == (["shared"] if case == "not-from-network" else ["network"])
    assert checked == ([] if case == "not-from-network" else [False])


def test_an_early_failure_keeps_its_own_reason(make_rig, monkeypatch: pytest.MonkeyPatch) -> None:
    class Failed:
        last_error = "worker refused"
        sdk_client = type("Client", (), {"downloads_sdk": True})()

        def wait_ready(self, *, timeout: float) -> bool:
            return False

        def stop(self) -> None:
            pass

    launcher = launcher_module.HarnessLauncher(
        agent_sdk_factory=lambda spec: Failed(),
        python_delivery_gate=python_worker_delivery_gate,
        recorded_codex_versions=recorded_codex_versions,
    )
    with pytest.raises(RuntimeError, match="worker refused"):
        launcher.start(HarnessLaunchSpec("claude", "a1", True))


def test_a_uv_that_cannot_run_confirms_nothing(make_rig, tmp_path: Path) -> None:
    rig = make_rig()
    command = rig.client(uv=str(tmp_path / "absent")).command
    assert not sdk_cache.sdk_is_missing(command, rig.environment("a1"))


@pytest.mark.parametrize("explicit_config", [False, True])
def test_the_powershell_form_keeps_every_argument(
    monkeypatch: pytest.MonkeyPatch, explicit_config: bool
) -> None:
    monkeypatch.setenv("SYSTEMDRIVE", "C:")
    monkeypatch.setenv("PROGRAMDATA", r"C:\ProgramData")
    assert not {"SYSTEMDRIVE", "PROGRAMDATA"}.intersection(
        whitelist_replacement_environment(os.environ)
    )
    config_path = r"C:\ProgramData\O'Brien’s tools\uv.toml"
    config = ("--config-file", config_path) if explicit_config else ()
    command = (
        r"C:\Users\O'Brien\my tools\uv.exe", *config, "run", "--cache-dir", "C:\\a ‘b’ $x `n\\uv",
        "--with", "sdk==1", "python", "w.py",
    )
    text = sdk_cache.sdk_not_downloaded_text(command, windows=True)
    said, line = text.split("\n")
    assert said.startswith(SdkNotDownloadedError.MARK) and "PowerShell" in said
    assert line.startswith("& '")
    quote = "['‘’‚‛]"
    items = re.findall(f"{quote}((?:{quote}{{2}}|[^'‘’‚‛])*){quote}(?: |$)", line)
    expected = [] if explicit_config else ["--no-config"]
    assert [re.sub(f"({quote}){quote}", r"\1", item) for item in items] == [
        command[0], *expected, *command[1:-1], "--version"
    ]
