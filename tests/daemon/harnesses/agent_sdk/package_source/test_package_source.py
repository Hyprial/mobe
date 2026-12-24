"""A Claude SDK download uses the chosen package source, and later starts find that copy (#2509).

The real uv runs against loopback indexes. Which source is fast is decided by
a stand-in: the measurement has its own tests in tests/kernel/package_source.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import http.server
import os
import shlex
import subprocess
import threading
import time
from pathlib import Path

import pytest

import mobe.core.edge.adapters.harness.agent_sdk as agent_sdk
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate, recorded_codex_versions
from mobe.core.edge.adapters.harness.agent_sdk import ClaudeAgentSdkProcess, sdk_cache, sdk_source
from mobe.core.runtime.harness.runtime.launcher import HarnessLauncher
from mobe.kernel import HarnessLaunchSpec, package_source
from mobe.kernel.impl.package_source import catalog, probe
from tests.daemon.harnesses.agent_sdk.cache_choice.support import WHEEL, Index, Rig, write_wheel
from tests.daemon.harnesses.agent_sdk.cache_choice.test_sdk_not_downloaded import _start_to_the_limit
from tests.support.actor_hosts import module_actor_host_registry

pytestmark = pytest.mark.anyio
DEFAULT = "--default-index"
REAL_CHOICE = package_source.choose_package_source


class ChoosingRig(Rig):
    """A rig whose Agents have no index of their own, so mobe chooses."""

    def environment(self, name: str) -> dict[str, str]:
        found = super().environment(name)
        del found["UV_DEFAULT_INDEX"]
        return found


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    index = Index(write_wheel(tmp_path))
    mirror = package_source.PackageSource("mirror", index.url, index.url.removesuffix("/simple"))
    for name in (catalog.NETWORK_ISOLATED_NAME, *catalog.USER_INDEX_NAMES):
        monkeypatch.delenv(name, raising=False)
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setattr(probe, "system_proxy_settings", dict)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "user" / "config"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "user" / "appdata"))
    monkeypatch.setattr(catalog, "system_config_directories", lambda environ: ())
    monkeypatch.setattr(package_source, "MIRROR_SOURCES", (mirror,))
    monkeypatch.setattr(sdk_source, "_FAILED", {})
    monkeypatch.setattr(sdk_source, "_CHOSEN", {})
    monkeypatch.setattr(sdk_source, "_FAILED_AT", {}, raising=False)
    built = ChoosingRig(tmp_path, index)
    built.mirror, built.asked = mirror, []

    def choose(environ, **options):
        built.asked.append(options)
        return package_source.PackageSourceChoice(mirror, "finished first", 1.0, measured=True)

    monkeypatch.setattr(package_source, "choose_package_source", choose)
    try:
        yield built
    finally:
        index.close()


async def _start(client) -> None:
    async with client:
        assert client.last_ready is not None


async def test_the_download_uses_the_chosen_source_and_the_next_start_finds_it(rig) -> None:
    first = rig.client()
    await _start(first)
    assert first.command[first.command.index(DEFAULT) + 1] == rig.mirror.index_url
    assert rig.index.downloads == 1
    assert rig.log.sources == ["network"]

    rig.index.requests.clear()
    second = rig.client("a2")
    await _start(second)
    assert "--offline" in second.command
    assert second.command[second.command.index(DEFAULT) + 1] == rig.mirror.index_url
    assert rig.log.sources == ["mirror"]
    assert rig.index.requests == []
    assert len(rig.asked) == 1


async def test_the_choice_stays_out_of_the_environment_of_the_worker(rig) -> None:
    client = rig.client()
    await _start(client)
    assert not [name for name in client._env if name.startswith("UV_")]


async def test_the_shared_check_of_the_started_command_looks_at_its_own_source(rig) -> None:
    client = rig.client()
    await _start(client)
    shared = dict(sdk_cache.offline_commands(client.command))["shared"]
    assert shared[shared.index(DEFAULT) + 1] == rig.mirror.index_url


@pytest.mark.parametrize("where", ["agent", "daemon", "project"])
async def test_an_index_of_the_user_is_left_alone(rig, monkeypatch, where) -> None:
    command = rig.client().command
    env = rig.environment("a1")
    if where == "agent":
        env["UV_DEFAULT_INDEX"] = rig.index.url
    elif where == "project":
        (rig.root / "uv.toml").write_text(f'[[index]]\nurl = "{rig.index.url}"\ndefault = true\n', encoding="utf-8")
    else:
        monkeypatch.setenv("UV_DEFAULT_INDEX", rig.index.url)
    assert sdk_source.mirror_commands(command, env) == ()
    assert await sdk_source.choose_sdk_source(command, env=env, seconds=5, logger=None) == command
    assert rig.asked == []


async def test_a_failed_mirror_is_followed_by_the_official_source(rig) -> None:
    command, env = rig.client().command, rig.environment("a1")
    first = await sdk_source.choose_sdk_source(command, env=env, seconds=5, logger=None)
    assert DEFAULT in first
    sdk_source.note_failed_download(first, env)
    for _ in range(2):
        assert await sdk_source.choose_sdk_source(command, env=env, seconds=5, logger=None) == command
    assert len(rig.asked) == 1


async def test_a_failed_official_source_is_followed_by_a_mirror(rig, monkeypatch) -> None:
    command, env = rig.client().command, rig.environment("a1")
    failed = []

    def following(environ, choice, **options):
        failed.append(choice.source)
        return package_source.PackageSourceChoice(rig.mirror, "the official source failed")

    monkeypatch.setattr(package_source, "next_package_source", following)
    sdk_source.note_failed_download(command, env)
    assert DEFAULT in await sdk_source.choose_sdk_source(command, env=env, seconds=5, logger=None)
    assert failed == [package_source.OFFICIAL_SOURCE]


async def test_only_a_failed_download_is_remembered(rig) -> None:
    command = rig.client().command
    for _, offline in sdk_cache.offline_commands(command):
        sdk_source.note_failed_download(offline, rig.environment("a1"))
    sdk_source.note_failed_download(("python", "bundled.py"), rig.environment("a1"))
    assert sdk_source._FAILED == {}


async def test_a_start_that_fails_to_download_is_remembered(rig) -> None:
    rig.index.close()
    client = rig.client()
    with pytest.raises(ConnectionError):
        await client.__aenter__()
    assert [choice.source for choice in sdk_source._FAILED.values()] == [rig.mirror]


@pytest.mark.parametrize(("seconds", "limit"), [(20.0, 3.0), (1.5, 1.5)])
async def test_the_measurement_stays_inside_the_time_of_the_checks(rig, seconds, limit) -> None:
    await sdk_source.choose_sdk_source(rig.client().command, env=rig.environment("a1"), seconds=seconds, logger=None)
    assert [options["limit"] for options in rig.asked] == [pytest.approx(limit, abs=0.2)]


async def test_without_time_left_nothing_is_measured(rig) -> None:
    command = rig.client().command
    found = await sdk_source.choose_sdk_source(command, env=rig.environment("a1"), seconds=0, logger=None)
    assert (found, rig.asked) == (command, [])


async def test_a_program_that_fails_with_a_complete_sdk_keeps_the_source(rig, tmp_path) -> None:
    write_wheel(tmp_path, source="raise SystemExit(3)\n")
    client = rig.client()
    with pytest.raises(ConnectionError):
        await client.__aenter__()
    assert rig.index.downloads == 1
    assert sdk_source._FAILED == {}


async def test_a_stopped_download_keeps_the_source(rig) -> None:
    rig.index.hold.set()
    client = rig.client()
    start = asyncio.create_task(client.__aenter__())
    async with asyncio.timeout(20):
        while not rig.index.downloads:
            await asyncio.sleep(0.01)
    await asyncio.to_thread(client._process_group.force_close)
    with pytest.raises(ConnectionError):
        await start
    assert sdk_source._FAILED == {}


async def test_both_sources_stay_in_use_after_they_failed(rig, monkeypatch) -> None:
    command, env = rig.client().command, rig.environment("a1")
    monkeypatch.setattr(
        package_source, "next_package_source",
        lambda environ, failed, **options: package_source.PackageSourceChoice(
            rig.mirror if failed.source == package_source.OFFICIAL_SOURCE else package_source.OFFICIAL_SOURCE, "next"
        ),
    )
    used = []
    for _ in range(4):
        found = await sdk_source.choose_sdk_source(command, env=env, seconds=5, logger=None)
        used.append(DEFAULT in found)
        sdk_source.note_failed_download(found, env)
    assert used == [True, False, True, False]


@pytest.mark.skipif(os.name == "nt", reason="checks the POSIX form of the command")
async def test_the_command_in_the_message_makes_a_start_without_network_work(rig) -> None:
    client = rig.client()
    client.downloads_sdk = True
    text = client.missing_sdk()
    said, line = text.split("\n")
    assert said == (
        "Claude SDK 没下完，所以这个 Agent 没有启动。下次启动会换用另一个下载源，请再启动一次；"
        "或者先在终端运行下面的命令（需要联网），命令完成后再启动这个 Agent："
    )
    assert f"{DEFAULT} {rig.mirror.index_url}" in line
    subprocess.run(shlex.split(line), env=rig.environment("user"), check=True, capture_output=True, timeout=60)
    rig.index.close()
    await _start(rig.client())
    assert rig.log.sources == ["mirror"]


@pytest.mark.skipif(os.name == "nt", reason="checks the POSIX form of the command")
async def test_a_user_with_an_own_index_gets_the_command_alone(rig, monkeypatch) -> None:
    monkeypatch.setenv("UV_DEFAULT_INDEX", rig.index.url)
    client = rig.client()
    client.downloads_sdk = True
    text = client.missing_sdk()
    assert "没有启动。请先在终端运行下面的命令" in text
    assert "下载源" not in text and DEFAULT not in text
    assert sdk_source._FAILED == {}


async def test_the_slowest_choice_adds_little_to_the_three_seconds(rig, monkeypatch) -> None:
    def slowest(environ, *, limit, **options):
        time.sleep(limit)
        return package_source.PackageSourceChoice(rig.mirror, "finished first", limit)

    monkeypatch.setattr(package_source, "choose_package_source", slowest)
    await _start(rig.client())
    assert [fields["elapsedSeconds"] < 8.0 for event, fields in rig.log.events if event == "worker.sdk_cache"] == [True]


async def test_agents_that_share_a_cache_measure_once(rig, monkeypatch) -> None:
    def slowly(environ, **options):
        rig.asked.append(options)
        time.sleep(0.3)
        return package_source.PackageSourceChoice(rig.mirror, "finished first", 0.3, measured=True)

    monkeypatch.setattr(package_source, "choose_package_source", slowly)
    found = await asyncio.gather(*(
        sdk_source.choose_sdk_source(rig.client(name).command, env=rig.environment(name), seconds=5, logger=None)
        for name in ("a1", "a2", "a3")
    ))
    assert all(DEFAULT in command for command in found)
    assert len(rig.asked) == 1


async def test_an_old_choice_is_measured_again(rig, monkeypatch) -> None:
    monkeypatch.setattr(sdk_source, "_CHOICE_SECONDS", 0.0)
    for _ in range(2):
        await sdk_source.choose_sdk_source(rig.client().command, env=rig.environment("a1"), seconds=5, logger=None)
    assert len(rig.asked) == 2


class FastButIncomplete:
    """A mirror that serves the sample at once and lists the SDK, but does not have its file."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        self.body = b"sample" * 1000
        self.sample = catalog.PackageSample("iniconfig", "packages/sample.whl", len(self.body), hashlib.sha256(self.body).hexdigest())
        mirror = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def do_HEAD(self) -> None:
                mirror.requests.append(self.path)
                self.send_error(404)

            def do_GET(self) -> None:
                mirror.requests.append(self.path)
                pages = {
                    "/simple/iniconfig/": b'<a href="/packages/sample.whl">sample.whl</a>',
                    "/simple/claude-agent-sdk/": f'<a href="/files/{WHEEL}">{WHEEL}</a>'.encode(),
                    "/packages/sample.whl": mirror.body,
                }
                if self.path not in pages:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html" if "/simple/" in self.path else "application/octet-stream")
                self.send_header("Content-Length", str(len(pages[self.path])))
                self.end_headers()
                self.wfile.write(pages[self.path])

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.root = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.mark.skipif(os.name == "nt", reason="the stand-in uv is a POSIX script")
def test_a_quick_download_failure_changes_the_source_within_one_start(rig, monkeypatch) -> None:
    """The real measurement, launcher, reconnect loop and uv; only the official address is a loopback one."""

    broken = FastButIncomplete()
    mirror = package_source.PackageSource("mirror", f"{broken.root}/simple", broken.root)
    unreachable = package_source.PackageSource("pypi", "http://127.0.0.1:9/simple", "http://127.0.0.1:9")
    monkeypatch.setattr(package_source, "MIRROR_SOURCES", (mirror,))
    monkeypatch.setattr(package_source, "choose_package_source", functools.partial(
        REAL_CHOICE, official=unreachable, mirrors=(mirror,), sample=broken.sample,
    ))
    uv = rig.root / "uv"
    uv.write_text(
        '#!/bin/sh\ncase " $* " in *" --default-index "*) ;; '
        f'*) shift; set -- run --default-index "{rig.index.url}" "$@";; esac\n'
        f'exec {shlex.quote(rig.uv)} "$@"\n',
        encoding="utf-8",
    )
    uv.chmod(0o755)
    clients = []

    def create(spec, **options):
        clients.append(rig.client(uv=str(uv), process_group=options["process_group"]))
        return clients[-1]

    monkeypatch.setattr(agent_sdk, "create_claude_sdk_client", create)
    launcher = HarnessLauncher(
        agent_sdk_factory=lambda spec: ClaudeAgentSdkProcess(
            spec, env=rig.environment("a1"), actor_host_fallback=module_actor_host_registry
        ),
        actor_host_fallback=module_actor_host_registry,
        python_delivery_gate=python_worker_delivery_gate,
        recorded_codex_versions=recorded_codex_versions,
    )
    process = None
    try:
        process = launcher.start(HarnessLaunchSpec("claude", "a1", True, cwd=str(rig.root)))
        assert process.running
    finally:
        if process is not None:
            process.stop()
        broken.close()
    assert [DEFAULT in client.command for client in clients] == [True, False]
    assert f"/files/{WHEEL}" in broken.requests
    assert rig.index.downloads == 1


@pytest.mark.skipif(os.name == "nt", reason="the stand-in uv is a POSIX script")
async def test_a_stop_that_ends_uv_with_an_error_code_keeps_the_source(rig) -> None:
    started = rig.root / "started"
    uv = rig.root / "uv"
    uv.write_text(
        f'#!/bin/sh\ncase " $* " in *" --offline "*) exec {shlex.quote(rig.uv)} "$@";; esac\n'
        f"trap 'exit 1' TERM\ntouch {shlex.quote(str(started))}\nsleep 30 & wait\n",
        encoding="utf-8",
    )
    uv.chmod(0o755)
    client = rig.client(uv=str(uv))
    start = asyncio.create_task(client.__aenter__())
    async with asyncio.timeout(20):
        while not started.exists():
            await asyncio.sleep(0.01)
    await asyncio.to_thread(client._process_group.force_close)
    with pytest.raises(ConnectionError):
        await start
    assert sdk_source._FAILED == {}


async def test_a_cancelled_download_keeps_the_source(rig) -> None:
    rig.index.hold.set()
    client = rig.client()
    start = asyncio.create_task(client.__aenter__())
    async with asyncio.timeout(20):
        while not rig.index.downloads:
            await asyncio.sleep(0.01)
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    assert sdk_source._FAILED == {}


async def test_a_stop_during_the_measurement_ends_the_start_at_once(rig, monkeypatch) -> None:
    measuring, finish = threading.Event(), threading.Event()

    def slowly(environ, **options):
        measuring.set()
        finish.wait(20)
        return package_source.PackageSourceChoice(rig.mirror, "finished first", measured=True)

    monkeypatch.setattr(package_source, "choose_package_source", slowly)
    client = rig.client()
    start = asyncio.create_task(client.__aenter__())
    try:
        async with asyncio.timeout(20):
            while not measuring.is_set():
                await asyncio.sleep(0.01)
        client._process_group.force_close()
        began = time.monotonic()
        with pytest.raises(ConnectionError, match="stopping"):
            await start
        assert time.monotonic() - began < 2
        assert rig.index.requests == []
    finally:
        finish.set()


async def test_a_late_failure_of_the_source_that_was_left_changes_nothing(rig) -> None:
    command, env = rig.client().command, rig.environment("a1")
    mirror = await sdk_source.choose_sdk_source(command, env=env, seconds=5, logger=None)
    sdk_source.note_failed_download(mirror, env)
    assert await sdk_source.choose_sdk_source(command, env=env, seconds=5, logger=None) == command
    sdk_source.note_failed_download(mirror, env)
    assert sdk_source._FAILED == {}


async def test_a_choice_without_a_measured_source_is_kept_only_briefly(rig, monkeypatch) -> None:
    def nothing(environ, **options):
        rig.asked.append(options)
        return package_source.PackageSourceChoice(package_source.OFFICIAL_SOURCE, "no source was fast enough")

    monkeypatch.setattr(package_source, "choose_package_source", nothing)
    monkeypatch.setattr(sdk_source, "_UNMEASURED_SECONDS", 0.0)
    for _ in range(2):
        await sdk_source.choose_sdk_source(rig.client().command, env=rig.environment("a1"), seconds=5, logger=None)
    assert len(rig.asked) == 2


@pytest.mark.skipif(os.name == "nt", reason="uses a POSIX shell")
def test_a_download_that_reaches_the_limit_says_so_and_the_next_start_changes_the_source(rig, monkeypatch) -> None:
    rig.index.hold.set()
    error, row = _start_to_the_limit(rig, monkeypatch)
    assert "下次启动会换用另一个下载源" in str(error)
    assert row["state"] == "failed"
    assert [choice.source for choice in sdk_source._FAILED.values()] == [rig.mirror]
    command = rig.client().command
    found = asyncio.run(sdk_source.choose_sdk_source(command, env=rig.environment("a1"), seconds=5, logger=None))
    assert found == command


async def test_a_start_that_is_already_stopped_measures_nothing(rig) -> None:
    with pytest.raises(ConnectionError, match="stopping"):
        await sdk_source.choose_sdk_source(
            rig.client().command, env=rig.environment("a1"), seconds=5, logger=None, stopped=lambda: True
        )
    assert rig.asked == []


async def test_no_usable_mirror_is_kept_only_briefly_after_a_failure(rig, monkeypatch) -> None:
    command, env = rig.client().command, rig.environment("a1")
    monkeypatch.setattr(package_source, "next_package_source", lambda *args, **options: None)
    monkeypatch.setattr(sdk_source, "_UNMEASURED_SECONDS", 0.0)
    sdk_source.note_failed_download(command, env)
    assert await sdk_source.choose_sdk_source(command, env=env, seconds=5, logger=None) == command
    assert DEFAULT in await sdk_source.choose_sdk_source(command, env=env, seconds=5, logger=None)


async def test_a_failure_reported_while_the_source_changes_is_dropped(rig, monkeypatch) -> None:
    command, env = rig.client().command, rig.environment("a1")

    def following(environ, failed, **options):
        sdk_source.note_failed_download(command, env)
        return package_source.PackageSourceChoice(rig.mirror, "the official source failed", measured=True)

    monkeypatch.setattr(package_source, "next_package_source", following)
    sdk_source.note_failed_download(command, env)
    assert DEFAULT in await sdk_source.choose_sdk_source(command, env=env, seconds=5, logger=None)
    assert sdk_source._FAILED == {}


async def test_a_start_without_time_to_measure_uses_the_recent_choice(rig, monkeypatch) -> None:
    await sdk_source.choose_sdk_source(rig.client().command, env=rig.environment("a1"), seconds=5, logger=None)
    monkeypatch.setattr(sdk_cache, "OFFLINE_CHECK_SECONDS", 2 * sdk_cache._REAP_SECONDS)
    second = rig.client("a2")
    await _start(second)
    assert second.command[second.command.index(DEFAULT) + 1] == rig.mirror.index_url
    assert "--offline" not in second.command
    assert len(rig.asked) == 1


@pytest.mark.parametrize("why", ["failed", "old"])
async def test_a_recent_choice_that_no_longer_holds_is_not_used_without_measuring(rig, monkeypatch, why) -> None:
    command, env = rig.client().command, rig.environment("a1")
    if why == "old":
        monkeypatch.setattr(sdk_source, "_CHOICE_SECONDS", 0.0)
    chosen = await sdk_source.choose_sdk_source(command, env=env, seconds=5, logger=None)
    if why == "failed":
        sdk_source.note_failed_download(chosen, env)
    assert await sdk_source.choose_sdk_source(command, env=env, seconds=0, logger=None) == command


NO_SOURCE = "没有启动。官方源和镜像现在都用不了或太慢，请先检查网络，再在"


async def test_after_both_sources_failed_the_message_asks_to_check_the_network(rig) -> None:
    texts = []
    for _ in range(2):
        client = rig.client()
        client.command = await sdk_source.choose_sdk_source(client.command, env=client._env, seconds=5, logger=None)
        client.downloads_sdk = True
        texts.append((DEFAULT in client.command, client.missing_sdk()))
    (first_mirror, first), (second_mirror, second) = texts
    assert (first_mirror, second_mirror) == (True, False)
    assert "下次启动会换用另一个下载源" in first
    assert NO_SOURCE in second
    assert "下次启动" not in second


async def test_without_a_usable_source_the_message_does_not_promise_another_one(rig, monkeypatch) -> None:
    monkeypatch.setattr(
        package_source, "choose_package_source",
        lambda environ, **options: package_source.PackageSourceChoice(package_source.OFFICIAL_SOURCE, "no source is available"),
    )
    client = rig.client()
    client.command = await sdk_source.choose_sdk_source(client.command, env=client._env, seconds=5, logger=None)
    client.downloads_sdk = True
    text = client.missing_sdk()
    assert NO_SOURCE in text
    assert DEFAULT not in text
