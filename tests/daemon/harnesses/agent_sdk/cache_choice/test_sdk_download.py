"""The daemon downloads the Claude SDK once, before the start limit begins (#2237).

The starts run the real launcher, actor and uv against a loopback index. Only
the 60 s limit of a start is shortened. While the index holds a download back,
it takes longer than that limit.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

import mobe.core.edge.adapters.harness.agent_sdk as agent_sdk
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate, recorded_codex_versions
from mobe.core.app.processes.supervisor import ManagedHarnessRuntime
from mobe.core.edge.adapters.harness.agent_sdk import ClaudeAgentSdkProcess, sdk_cache, sdk_download
from mobe.core.edge.adapters.harness.agent_sdk.sdk_download import SdkDownload
from mobe.core.runtime.harness.runtime import launcher as launcher_module
from mobe.core.runtime.ports.interface import SdkDownloadPending, SdkNotDownloadedError
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.harnesses.agent_sdk.cache_choice.support import ExitedCheck, Index, Log, Rig, SlowToStop, write_wheel
from tests.support.actor_hosts import module_actor_host_registry

_LIMIT = 8.0

posix = pytest.mark.skipif(os.name == "nt", reason="the stand-in uv is a POSIX script")


@pytest.fixture
def rig(tmp_path: Path):
    root = tmp_path / "it's a dir"
    root.mkdir()
    index = Index(write_wheel(root))
    yield Rig(root, index)
    index.close()


@pytest.fixture
def daemon(rig: Rig, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(launcher_module, "START_TIMEOUT_SECONDS_DEFAULT", _LIMIT - 2)
    monkeypatch.setitem(sdk_cache.CHECK_SECONDS, "shared", 3.0)
    monkeypatch.setattr(
        agent_sdk, "create_claude_sdk_client",
        lambda spec, **options: rig.client(
            spec.name, uv=rig.uv_of.get(spec.name), process_group=options["process_group"]
        ),
    )
    launcher = launcher_module.HarnessLauncher(
        agent_sdk_factory=lambda spec: ClaudeAgentSdkProcess(
            spec, env=rig.environment(spec.name), actor_host_fallback=module_actor_host_registry,
            sdk_download=launcher._sdk_download,
        ),
        actor_host_fallback=module_actor_host_registry,
        python_delivery_gate=python_worker_delivery_gate,
        recorded_codex_versions=recorded_codex_versions,
    )
    runtime = ManagedHarnessRuntime(
        launcher, start_timeout_seconds=_LIMIT, failure_budget=3, restart_backoff_seconds=60.0
    )
    try:
        yield runtime
    finally:
        rig.index.released.set()
        runtime.stop()


@pytest.fixture
def download():
    one = SdkDownload()
    yield one
    one.close()


def _spec(rig: Rig, name: str) -> HarnessLaunchSpec:
    return HarnessLaunchSpec("claude", name, True, cwd=str(rig.root))


def _rows(runtime: ManagedHarnessRuntime) -> dict[object, dict[str, object]]:
    return {row["name"]: row for row in runtime.status()}


def _until(condition, seconds: float = 30.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "the condition did not come true in time"
        time.sleep(0.05)


def _reconciled(runtime: ManagedHarnessRuntime, *names: str, key: str, value: object):
    def reached() -> bool:
        runtime.reconcile()
        rows = _rows(runtime)
        return all(rows[name].get(key) == value for name in names)

    return reached


def _left(rig: Rig) -> list[Path]:
    """What an interrupted download leaves at the top of the shared cache."""

    return sorted(rig.shared.glob(".tmp*"))


def _check(rig: Rig, uv: str | None = None) -> tuple[str, ...]:
    return sdk_cache._check_command(rig.client(uv=uv).command)


def _caches(rig: Rig) -> list[Path]:
    return sdk_cache._shared_caches(rig.client().command)


def _refusal(download: SdkDownload, rig: Rig, uv: str | None = None) -> Exception:
    return download.refusal(_check(rig, uv), env=rig.environment("a1"), logger=None, began=time.monotonic())


def _ended(pending: Exception) -> sdk_download._Run:
    assert isinstance(pending, SdkDownloadPending)
    _until(lambda: not pending.sdk_download.running)
    return pending.sdk_download


@pytest.mark.parametrize("restored", [False, True], ids=["start", "restore"])
def test_two_agents_wait_for_one_download_that_outlasts_the_limit(
    rig: Rig, daemon: ManagedHarnessRuntime, restored: bool
) -> None:
    rig.index.hold.set()
    specs = (_spec(rig, "a1"), _spec(rig, "a2"))
    if restored:
        daemon.restore(specs)
    else:
        for spec in specs:
            assert daemon.start(spec)
    _until(lambda: all(str(row.get("error")).startswith(SdkDownloadPending.MARK) for row in daemon.status()))
    _until(lambda: rig.index.downloads == 1)

    time.sleep(_LIMIT + 1)
    daemon.reconcile()

    for row in _rows(daemon).values():
        assert str(row["error"]).startswith(SdkDownloadPending.MARK)
        assert row.get("state") not in ("failed", "retrying")
        assert not row["running"] and not row.get("starting")

    rig.index.released.set()
    _until(_reconciled(daemon, "a1", "a2", key="running", value=True))
    assert rig.index.downloads == 1
    assert all(row.get("error") is None for row in daemon.status())


def test_a_failed_download_is_said_once_and_only_a_manual_start_tries_again(
    rig: Rig, daemon: ManagedHarnessRuntime
) -> None:
    rig.index.hold.set()
    rig.index.gone.set()
    for name in ("a1", "a2"):
        assert daemon.start(_spec(rig, name))
    rig.index.released.set()
    _until(_reconciled(daemon, "a1", "a2", key="state", value="failed"))
    asked = rig.index.downloads
    for _ in range(5):
        daemon.reconcile()
        time.sleep(0.1)

    for row in _rows(daemon).values():
        assert row["error"] == "组件没有下载成功：连不上下载源，或下载中断。请检查网络后手动启动"
    assert rig.index.downloads == asked

    rig.index.gone.clear()
    assert daemon.start(_spec(rig, "a1"))
    _until(_reconciled(daemon, "a1", key="running", value=True))
    assert _rows(daemon)["a2"]["state"] == "failed"


def test_removing_one_waiting_agent_leaves_the_download_to_the_other(
    rig: Rig, daemon: ManagedHarnessRuntime
) -> None:
    rig.index.hold.set()
    for name in ("a1", "a2"):
        assert daemon.start(_spec(rig, name))
    _until(lambda: rig.index.downloads == 1)

    daemon.remove("claude", "a1")
    rig.index.released.set()
    _until(_reconciled(daemon, "a2", key="running", value=True))

    assert "a1" not in _rows(daemon) or not _rows(daemon)["a1"]["running"]
    assert rig.index.downloads == 1


def test_a_downloaded_sdk_starts_the_next_agent_without_the_network(
    rig: Rig, daemon: ManagedHarnessRuntime
) -> None:
    assert daemon.start(_spec(rig, "a1"))
    _until(_reconciled(daemon, "a1", key="running", value=True))
    rig.index.requests.clear()

    assert daemon.start(_spec(rig, "a2"))

    assert _rows(daemon)["a2"]["running"]
    assert rig.log.sources == ["shared"]
    assert rig.index.requests == []


@posix
def test_a_daemon_stop_ends_the_download_and_begins_no_other(rig: Rig, download: SdkDownload) -> None:
    uv, pid = rig.root / "uv", rig.root / "pid"
    uv.write_text(f'#!/bin/sh\necho $$ > "{pid}"\nexec "{rig.uv}" "$@"\n', encoding="utf-8")
    uv.chmod(0o755)
    rig.index.hold.set()
    pending = _refusal(download, rig, str(uv))
    assert isinstance(pending, SdkDownloadPending)
    _until(lambda: rig.index.downloads == 1)
    run = pending.sdk_download
    group = int(pid.read_text())
    os.killpg(group, 0)

    began = time.monotonic()
    download.close()

    assert time.monotonic() - began < 5
    _until(lambda: not run.running, 5)
    with pytest.raises(ProcessLookupError):
        os.killpg(group, 0)
    assert isinstance(_refusal(download, rig), ConnectionError)
    assert rig.index.downloads == 1


def test_the_time_limit_ends_the_download(
    rig: Rig, download: SdkDownload, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sdk_download, "DOWNLOAD_LIMIT_SECONDS", 2.0)
    rig.index.hold.set()
    run = _ended(_refusal(download, rig))
    assert run.failure == "组件没有下载成功：下载超时。请检查网络后手动启动"


@posix
def test_the_next_daemon_deletes_what_an_interrupted_download_left(
    rig: Rig, download: SdkDownload, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sdk_download, "DOWNLOAD_LIMIT_SECONDS", 3.0)
    rig.index.hold.set()
    assert _ended(_refusal(download, rig)).failure is not None
    left = _left(rig)
    assert left
    other = subprocess.Popen(
        _check(rig), env=rig.environment("other"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        _until(lambda: rig.index.downloads == 2)
        SdkDownload().sweep(_caches(rig), None)
        assert set(left) <= set(_left(rig))

        rig.index.released.set()
        assert other.wait(30) == 0
    finally:
        other.kill()
        other.wait()

    SdkDownload().sweep(_caches(rig), None)
    assert _left(rig) == []


@posix
def test_a_sweep_leaves_running_agents_and_finished_packages_alone(
    rig: Rig, daemon: ManagedHarnessRuntime
) -> None:
    assert daemon.start(_spec(rig, "a1"))
    _until(_reconciled(daemon, "a1", key="running", value=True))
    kept = {path for name in ("archive-v0", "builds-v0") for path in (rig.shared / name).rglob("*")}
    assert any(path.parent.name == "builds-v0" and path.name.startswith(".tmp") for path in kept)
    lock, seen = sdk_download.ProcessFileLock, []

    class Free(lock):
        def acquire(self, timeout: float, **options: float) -> None:
            seen.append(self.path)

        def release(self) -> None:
            pass

    (rig.shared / ".tmpleft").mkdir()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sdk_download, "ProcessFileLock", Free)
        SdkDownload().sweep(_caches(rig), None)

    assert seen == [rig.shared / ".lock"]
    assert _left(rig) == []
    assert all(path.exists() or path.is_symlink() for path in kept)
    assert _rows(daemon)["a1"]["running"]


@pytest.mark.anyio
async def test_a_file_that_cannot_be_deleted_is_logged_and_does_not_stop_the_start(
    rig: Rig, download: SdkDownload, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.fill(shared=True)
    left = rig.shared / ".tmpleft"
    left.mkdir()
    (left / "in-use").touch()
    unlink, refused = os.unlink, []

    def in_use(path: object, *args: object, **options: object) -> None:
        if os.path.basename(os.fsdecode(path)) == "in-use":
            refused.append(path)
            raise PermissionError(13, "the file is used by another process")
        unlink(path, *args, **options)

    monkeypatch.setattr(os, "unlink", in_use)
    client = rig.client()
    client.sdk_download = download

    async with client:
        assert client.last_ready is not None

    assert refused
    assert ("worker.sdk_sweep", {"notDeleted": ["uv/.tmpleft"]}) in rig.log.events
    assert rig.log.sources == ["shared"]


def test_a_slower_start_shares_the_outcome_of_the_download_it_missed(rig: Rig, download: SdkDownload) -> None:
    began = time.monotonic()
    rig.index.gone.set()
    run = _ended(_refusal(download, rig))
    asked = rig.index.downloads

    late = download.refusal(_check(rig), env=rig.environment("a2"), logger=None, began=began)

    assert isinstance(late, SdkNotDownloadedError) and str(late) == run.failure
    assert rig.index.downloads == asked


def test_a_reconnecting_agent_never_repeats_a_failed_download(rig: Rig, download: SdkDownload) -> None:
    rig.index.gone.set()
    run = _ended(_refusal(download, rig))
    asked = rig.index.downloads

    again = download.refusal(
        _check(rig), env=rig.environment("a1"), logger=None, began=time.monotonic(), reconnects=True
    )

    assert isinstance(again, SdkNotDownloadedError) and str(again) == run.failure
    assert rig.index.downloads == asked


def _broken(rig: Rig) -> str:
    """A uv that says why it cannot start the Agent, which has nothing to do with the SDK."""

    uv = rig.root / "uv"
    uv.write_text(
        '#!/bin/sh\ncase " $* " in *" --offline "*) exit 3;; esac\necho "this Agent is broken" >&2; exit 3\n', encoding="utf-8",
    )
    uv.chmod(0o755)
    return str(uv)


@posix
def test_an_agent_with_another_fault_shows_it_and_harms_no_running_agent(
    rig: Rig, daemon: ManagedHarnessRuntime
) -> None:
    assert daemon.start(_spec(rig, "a1"))
    _until(_reconciled(daemon, "a1", key="running", value=True))
    rig.uv_of["a2"] = _broken(rig)

    with pytest.raises(RuntimeError, match="claude harness failed to start"):
        daemon.start(_spec(rig, "a2"))

    assert _rows(daemon)["a1"]["running"]
    assert rig.index.downloads == 1


def test_a_download_that_does_not_help_is_not_repeated(rig: Rig, download: SdkDownload) -> None:
    assert _ended(_refusal(download, rig)).failure is None
    assert _refusal(download, rig) is None
    assert rig.index.downloads == 1


@posix
def test_a_full_disk_is_named(rig: Rig, download: SdkDownload) -> None:
    uv = rig.root / "uv"
    uv.write_text("#!/bin/sh\necho 'error: No space left on device (os error 28)' >&2\nexit 2\n", encoding="utf-8")
    uv.chmod(0o755)
    run = _ended(_refusal(download, rig, str(uv)))
    assert run.failure == "组件没有下载成功：磁盘空间不足。请清理磁盘后手动启动"


def test_a_uv_that_cannot_run_ends_the_download(rig: Rig, download: SdkDownload, tmp_path: Path) -> None:
    run = _ended(_refusal(download, rig, str(tmp_path / "absent")))
    assert run.failure == "组件没有下载成功：无法运行下载程序。请查看日志后手动启动"


@posix
@pytest.mark.anyio
async def test_checks_that_ran_out_of_time_begin_no_download(
    rig: Rig, download: SdkDownload, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.fill(shared=True)
    uv = rig.root / "uv"
    uv.write_text(
        f'#!/bin/sh\ncase " $* " in *" --offline "*) sleep 60 & wait;; esac\nexec "{rig.uv}" "$@"\n', encoding="utf-8"
    )
    uv.chmod(0o755)
    monkeypatch.setattr(sdk_cache, "CHECK_SECONDS", {"agent": 1.5, "shared": 2.5})
    client = rig.client(uv=str(uv))
    client.sdk_download = download

    async with client:
        assert client.last_ready is not None

    assert rig.log.sources == ["network"]
    assert download._run is None


class _Asked:
    """Stands in for the download of the daemon and keeps the commands that it was asked to run."""

    def __init__(self, *, running: bool = False) -> None:
        self.running = running
        self.commands: list[tuple[str, ...]] = []

    def sweep(self, caches: object, logger: object) -> None:
        pass

    def refusal(self, command: tuple[str, ...], **options: object) -> Exception:
        self.commands.append(command)
        return ConnectionError("asked for the download")


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("codes", "skipped", "target"),
    [
        ({"agent": 1, "shared": 1}, (), "uv"),
        ({"agent": 1, "shared": 97}, (), "uv-2"),
        ({"shared": 1}, ("agent",), "uv"),
        ({"agent": None, "shared": 1}, (), "uv"),
        ({"agent": 1, "shared": None}, (), None),
        ({"agent": 1}, ("shared",), None),
        ({}, ("agent", "shared"), None),
    ],
    ids=["missing", "damaged", "own-failed", "own-unchecked", "unchecked", "shared-failed", "both-failed"],
)
async def test_only_a_shared_cache_that_is_known_to_lack_the_sdk_is_filled(
    tmp_path: Path, codes: dict[str, int | None], skipped: tuple[str, ...], target: str | None
) -> None:
    command = ("uv", "run", "--cache-dir", str(tmp_path / "uv"), "worker")
    offline = dict(sdk_cache.offline_commands(command))
    failed = {offline[name] for name in skipped}
    download, checked = _Asked(), []

    async def spawn(argv: tuple[str, ...], **options: object) -> ExitedCheck:
        name = "shared" if "--cache-dir" in argv else "agent"
        checked.append(name)
        code = codes[name]
        if code is None:
            raise OSError("cannot start the check")
        return ExitedCheck(code)

    async def choose() -> tuple[str, ...]:
        return await sdk_cache.choose_sdk_cache(
            command, spawn=spawn, started=lambda process: None, group=SlowToStop(seconds=0.0),
            env={}, logger=Log(), failed=failed, download=download,
        )

    if target is None:
        assert await choose() == command
        assert download.commands == []
        assert failed == set()
    else:
        with pytest.raises(ConnectionError, match="asked for the download"):
            await choose()
        assert download.commands == [("uv", "run", "--cache-dir", str(tmp_path / target), "--version")]
        assert failed == {offline[name] for name in skipped}
    assert checked == list(codes)


@pytest.mark.anyio
async def test_a_check_that_a_download_overtakes_waits_for_the_download(tmp_path: Path) -> None:
    download = _Asked()

    async def spawn(argv: tuple[str, ...], **options: object) -> ExitedCheck:
        if "--cache-dir" not in argv:
            return ExitedCheck(1)
        download.running = True
        raise OSError("no result while uv holds the lock of the cache")

    with pytest.raises(ConnectionError, match="asked for the download"):
        await sdk_cache.choose_sdk_cache(
            ("uv", "run", "--cache-dir", str(tmp_path / "uv"), "worker"), spawn=spawn,
            started=lambda process: None, group=SlowToStop(seconds=0.0), env={}, logger=Log(), download=download,
        )


@pytest.mark.anyio
async def test_a_running_download_is_waited_for_without_a_check_of_its_cache(tmp_path: Path) -> None:
    download, checked = _Asked(running=True), []

    async def spawn(argv: tuple[str, ...], **options: object) -> ExitedCheck:
        checked.append("shared" if "--cache-dir" in argv else "agent")
        return ExitedCheck(1)

    with pytest.raises(ConnectionError, match="asked for the download"):
        await sdk_cache.choose_sdk_cache(
            ("uv", "run", "--cache-dir", str(tmp_path / "uv"), "worker"), spawn=spawn,
            started=lambda process: None, group=SlowToStop(seconds=0.0), env={}, logger=Log(), download=download,
        )
    assert checked == ["agent"]


def _damage(rig: Rig) -> list[Path]:
    damaged = list(rig.shared.glob("archive-v*/*/claude_agent_sdk/_bundled/claude"))
    assert damaged
    for path in damaged:
        path.write_bytes(b"")
    return damaged


def test_a_cache_damaged_after_the_download_is_replaced_by_another_download(
    rig: Rig, daemon: ManagedHarnessRuntime
) -> None:
    assert daemon.start(_spec(rig, "a1"))
    _until(_reconciled(daemon, "a1", key="running", value=True))
    _damage(rig)
    rig.index.hold.set()

    assert daemon.start(_spec(rig, "a2"))
    _until(lambda: rig.index.downloads == 2)
    time.sleep(_LIMIT + 1)
    daemon.reconcile()
    assert str(_rows(daemon)["a2"]["error"]).startswith(SdkDownloadPending.MARK)

    rig.index.released.set()
    _until(_reconciled(daemon, "a2", key="running", value=True))
    assert rig.log.sources == ["shared"]
    assert rig.index.downloads == 2


def test_a_failed_download_says_nothing_about_another_cache(rig: Rig, download: SdkDownload) -> None:
    rig.index.gone.set()
    first = _ended(_refusal(download, rig))
    assert first.failure is not None
    rig.index.gone.clear()
    command = tuple(str(rig.shared.with_name("uv-2")) if part == str(rig.shared) else part for part in _check(rig))

    second = download.refusal(
        command, env=rig.environment("a1"), logger=None, began=time.monotonic(), reconnects=True
    )

    assert _ended(second) is not first
    assert second.sdk_download.failure is None


def test_a_damaged_shared_cache_is_replaced_by_the_download(rig: Rig, daemon: ManagedHarnessRuntime) -> None:
    rig.fill(shared=True)
    damaged = _damage(rig)

    assert daemon.start(_spec(rig, "a1"))
    _until(_reconciled(daemon, "a1", key="running", value=True))

    assert rig.log.sources == ["shared"]
    assert rig.index.downloads == 1
    assert list(rig.shared.with_name("uv-2").glob("archive-v*/*/claude_agent_sdk/_bundled/claude"))
    assert all(path.exists() for path in damaged)


@pytest.mark.anyio
async def test_the_newest_shared_cache_is_filled_and_every_one_is_swept(rig: Rig, download: SdkDownload) -> None:
    newest = rig.shared.with_name("uv-2")
    for cache in (rig.shared, newest):
        (cache / ".tmpleft").mkdir(parents=True)
        (cache / ".lock").touch()
    client = rig.client()
    client.sdk_download = download

    with pytest.raises(SdkDownloadPending) as pending:
        await client.__aenter__()

    assert not (rig.shared / ".tmpleft").exists() and not (newest / ".tmpleft").exists()
    assert _ended(pending.value).failure is None
    assert list(newest.glob("archive-v*/*/claude_agent_sdk/__init__.py"))
    assert not list(rig.shared.glob("archive-v*/*/claude_agent_sdk/__init__.py"))


@pytest.mark.anyio
@pytest.mark.parametrize("reconnects", [False, True])
async def test_only_a_first_start_ends_its_process_to_wait(
    rig: Rig, download: SdkDownload, reconnects: bool
) -> None:
    rig.index.hold.set()
    client = rig.client()
    client.sdk_download, client.reconnects = download, reconnects
    with pytest.raises(SdkDownloadPending) as pending:
        await client.__aenter__()
    assert pending.value.permanent_start_failure is not reconnects


def test_an_early_failure_keeps_its_own_reason() -> None:
    class Failed:
        last_error = "worker refused"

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
