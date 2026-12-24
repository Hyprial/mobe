"""A start that reaches its limit without the SDK says so and gives the download command (#2237).

The starts run the real launcher, actor and uv against a loopback index. Only
the 60 s limit is shortened. Four cases that look alike stay ordinary timeouts
with the retry they had: the check runs out of time, the check fails, the SDK
was not to be downloaded, and the SDK is complete but the program hangs.
"""

from __future__ import annotations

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
from mobe.core.runtime.ports.interface import SdkNotDownloadedError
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


@posix
def test_the_command_from_a_failed_start_makes_the_next_start_work(
    make_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make_rig()
    rig.index.hold.set()

    error, row = _start_to_the_limit(rig, monkeypatch)

    said, line = str(error).split("\n")
    assert said == (
        "Claude SDK 没下完，所以这个 Agent 没有启动。请先在终端运行下面的命令（需要联网），"
        "命令完成后再启动这个 Agent："
    )
    assert error.code == "HARNESS_START_FAILED"
    assert row["state"] == "failed"
    real = rig.client().command
    assert shlex.split(line) == [*real[:-1], "--version"]
    assert str(rig.shared) in real and "'" in str(rig.shared) and " " in str(rig.shared)

    rig.index.hold.clear()
    ran = subprocess.run(["/bin/sh", "-c", line], env=rig.environment("user"), capture_output=True, timeout=60)
    assert ran.returncode == 0, ran.stderr
    assert not sdk_cache.sdk_is_missing(real, rig.environment("a2"))
    checks = dict(sdk_cache.offline_commands(real))
    probe = [*checks["shared"][:-1], "--version"]
    assert subprocess.run(probe, env=rig.environment("a2"), capture_output=True, timeout=60).returncode == 0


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


def test_the_powershell_form_keeps_every_argument(make_rig) -> None:
    command = (r"C:\Users\O'Brien\my tools\uv.exe", "run", "--cache-dir", "C:\\a ‘b’ $x `n\\uv", "--with", "sdk==1", "w.py")
    text = sdk_cache.sdk_not_downloaded_text(command, windows=True)
    said, line = text.split("\n")
    assert said.startswith(SdkNotDownloadedError.MARK) and "PowerShell" in said
    assert line.startswith("& '")
    quote = "['‘’‚‛]"
    items = re.findall(f"{quote}((?:{quote}{{2}}|[^'‘’‚‛])*){quote}(?: |$)", line)
    assert [re.sub(f"({quote}){quote}", r"\1", item) for item in items] == [*command[:-1], "--version"]
