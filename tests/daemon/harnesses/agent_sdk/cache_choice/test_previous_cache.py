"""The #2531 cache choice retains the previous-cache cases from #2617 (#2237).

0.5.6.2 let uv use the cache of the Agent's own environment. The shared cache of
later versions is empty after an update, so the first start downloaded the whole
SDK again inside the start limit. These tests enter through ``choose_sdk_cache``
or a real client start; uv itself decides whether a cache is complete.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import os
import subprocess
import sys
import threading
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from mobe.core.edge.adapters.harness.agent_sdk import AGENT_SDK_VERSION, IsolatedAgentSdkClient, sdk_cache
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.core.runtime.ports.interface import whitelist_replacement_environment
from mobe.kernel import HarnessLaunchSpec

pytestmark = pytest.mark.anyio
WHEEL = f"claude_agent_sdk-{AGENT_SDK_VERSION}-py3-none-any.whl"
METADATA = f"Metadata-Version: 2.1\nName: claude-agent-sdk\nVersion: {AGENT_SDK_VERSION}\n".encode()
SDK = b"""
class ClaudeAgentOptions:
    def __init__(self, **kwargs): pass
class ResultMessage: pass
class ClaudeSDKClient:
    def __init__(self, options): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *args): return False
"""


class Agents:
    """One MOBE_HOME, updated from a version that kept one SDK copy per Agent."""

    def __init__(self, root: Path) -> None:
        self.root, self.index = root, "http://127.0.0.1:9/simple"
        self.shared = root / "mobe home" / "state" / "xdg" / "cache" / "uv"

    def own(self, name: str = "a1") -> Path:
        return self.root / name / "cache" / "uv"

    def client(self, name: str = "a1", **environment: str) -> IsolatedAgentSdkClient:
        home = self.root / name
        home.mkdir(exist_ok=True)
        return IsolatedAgentSdkClient(
            HarnessLaunchSpec(harness="claude", name=name, headless=True, cwd=str(self.root)),
            worker_channel=build_worker_channel(
                actor=f"agent:worker:node:{name}", session_ref=f"session-{name}",
                mobe_home=self.root / "mobe home", state_dir=self.root / "state",
            ),
            env={
                "HOME": str(home), "USERPROFILE": str(home), "LOCALAPPDATA": str(home / "local"),
                "XDG_CACHE_HOME": str(home / "cache"), "UV_DEFAULT_INDEX": self.index, **environment,
            },
        )


@pytest.fixture
def agents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Agents:
    monkeypatch.delenv("UV_CACHE_DIR", raising=False)
    monkeypatch.delenv("UV_NO_CACHE", raising=False)
    return Agents(tmp_path)


def _store(cache: Path, *, version: str = AGENT_SDK_VERSION, place: str = "archive-v0/Zx91") -> None:
    """Lay down only an SDK RECORD, for caches that must not satisfy a real offline uv check."""

    info = cache / place / f"claude_agent_sdk-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "RECORD").write_text("")


def _fill(agents: Agents, name: str = "a1", *, shared: bool = False) -> None:
    """Fill a cache with the real uv and the stand-in SDK from the loopback index."""

    client = agents.client(name)
    command = list(client.command)
    if not shared:
        at = command.index("--cache-dir")
        del command[at : at + 2]
    subprocess.run([*command, "--probe"], env=client._env, check=True, capture_output=True, timeout=60)


async def _choose(client: IsolatedAgentSdkClient) -> IsolatedAgentSdkClient:
    """Choose through the #2531 entry without starting the worker."""

    client.command = await sdk_cache.choose_sdk_cache(
        client.command,
        spawn=client._spawn,
        started=client._cache_check_started,
        group=client._process_group,
        env=client._env,
        logger=None,
    )
    return client


def _uses_shared(agents: Agents, client: IsolatedAgentSdkClient) -> bool:
    if "--cache-dir" not in client.command:
        return False
    assert client.command[client.command.index("--cache-dir") + 1] == str(agents.shared)
    return True


posix = pytest.mark.skipif(os.name == "nt", reason="the fixture uses an XDG cache there")


@posix
async def test_the_old_cache_is_used_with_the_command_of_the_old_version(agents: Agents, requests: list[str]) -> None:
    before = agents.client().command
    _fill(agents)
    requests.clear()

    after = (await _choose(agents.client())).command

    at = before.index("--cache-dir")
    assert after == (*before[:2], "--offline", *before[2:at], *before[at + 2 :])
    assert requests == []


@posix
@pytest.mark.parametrize("old", [True, False])
async def test_a_complete_cache_is_used_once_it_has_the_sdk(
    agents: Agents, requests: list[str], old: bool
) -> None:
    _fill(agents, shared=True)
    if old:
        _fill(agents)
    requests.clear()

    client = await _choose(agents.client())

    assert _uses_shared(agents, client) is not old
    assert "--offline" in client.command
    assert requests == []


@posix
@pytest.mark.parametrize("place", [".tmpOb2p3H", "builds-v0/.tmp5pND1r"])
async def test_a_half_downloaded_shared_cache_does_not_count(
    agents: Agents, requests: list[str], place: str
) -> None:
    _fill(agents, shared=True)
    unfinished = agents.shared / place
    unfinished.parent.mkdir(parents=True, exist_ok=True)
    (agents.shared / "archive-v0").rename(unfinished)
    _fill(agents)
    requests.clear()

    client = await _choose(agents.client())

    assert not _uses_shared(agents, client)
    assert "--offline" in client.command
    assert requests == []


@posix
@pytest.mark.parametrize("case", ["new", "half", "other-version", "no-package", "other-agent"])
async def test_without_a_complete_old_sdk_nothing_changes(
    agents: Agents, requests: list[str], case: str
) -> None:
    if case == "half":
        _fill(agents)
        (agents.own() / "archive-v0").rename(agents.own() / ".tmpOb2p3H")
    elif case == "other-version":
        _store(agents.own(), version="0.2.177")
    elif case == "no-package":
        (agents.own() / "archive-v0" / "Zx91").mkdir(parents=True)
    elif case == "other-agent":
        _fill(agents, "a2")
    requests.clear()

    client = await _choose(agents.client())

    assert _uses_shared(agents, client)
    assert "--offline" not in client.command
    assert requests == []


@posix
@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs POSIX permissions")
@pytest.mark.parametrize("locked", ["home", "own", "own-bucket", "own-package", "shared"])
async def test_an_unreadable_directory_follows_the_real_uv_check(
    agents: Agents, requests: list[str], locked: str
) -> None:
    """An unreadable package still passes uv's Python-version check; that is the damaged-cache limit."""
    _fill(agents)
    requests.clear()
    agents.shared.mkdir(parents=True)
    package = next((agents.own() / "archive-v0").iterdir())
    directory = {
        "home": agents.root / "a1", "own": agents.own(), "own-bucket": agents.own() / "archive-v0",
        "own-package": package, "shared": agents.shared,
    }[locked]
    directory.chmod(0)
    try:
        client = await _choose(agents.client())
        agent_is_chosen = locked in {"own-package", "shared"}
        assert _uses_shared(agents, client) is not agent_is_chosen
        assert ("--offline" in client.command) is agent_is_chosen
        assert requests == []
    finally:
        directory.chmod(0o700)


@posix
@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize(
    "variables",
    [{}, {"XDG_CACHE_HOME": ""}, {"XDG_CACHE_HOME": "relative"}, {"UV_CACHE_DIR": "explicit"}],
    ids=["xdg", "xdg-empty", "xdg-relative", "explicit"],
)
async def test_the_old_cache_is_where_uv_looks_for_it(
    agents: Agents, requests: list[str], variables: dict[str, str], native: bool
) -> None:
    variables = dict(variables)
    if "UV_CACHE_DIR" in variables:
        variables["UV_CACHE_DIR"] = str(agents.root / "explicit")
    client = agents.client(**variables)
    if native:
        if sys.platform != "darwin":
            pytest.skip("uv knows ~/Library/Caches only on macOS")
        (agents.root / "a1" / "Library" / "Caches" / "uv").mkdir(parents=True)

    asked = subprocess.run(
        [client.command[0], "cache", "dir"], env=client._env, check=True, capture_output=True, text=True, timeout=30
    )
    command = list(client.command)
    at = command.index("--cache-dir")
    del command[at : at + 2]
    subprocess.run([*command, "--probe"], env=client._env, check=True, capture_output=True, timeout=60)
    requests.clear()

    chosen = await _choose(agents.client(**variables))

    assert Path(asked.stdout.strip()).exists()
    assert not _uses_shared(agents, chosen)
    assert "--offline" in chosen.command
    assert requests == []


@pytest.mark.skipif(os.name != "nt", reason="uv uses the Windows known folder only there")
def test_on_windows_the_old_cache_is_below_the_local_application_data(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", os.environ["LOCALAPPDATA"])
    worker = whitelist_replacement_environment(os.environ, {"XDG_CACHE_HOME": "/xdg"})
    assert "LOCALAPPDATA" not in worker
    command = ("uv", "run", "--cache-dir", "shared", "python")
    agent = sdk_cache.offline_commands(command)[0][1]
    assert "--cache-dir" not in agent
    with_variable = subprocess.run(
        [command[0], "cache", "dir"], env=os.environ, check=True, capture_output=True, text=True, timeout=30
    )
    without_variable = subprocess.run(
        [command[0], "cache", "dir"], env=worker, check=True, capture_output=True, text=True, timeout=30
    )
    assert without_variable.stdout == with_variable.stdout
    monkeypatch.delenv("LOCALAPPDATA")
    assert "LOCALAPPDATA" not in worker


@pytest.fixture
def requests(agents: Agents) -> Iterator[list[str]]:
    """A loopback package index with a small stand-in SDK; yields every path that was asked for."""

    info = f"claude_agent_sdk-{AGENT_SDK_VERSION}.dist-info"
    files = {
        "claude_agent_sdk/__init__.py": SDK, f"{info}/METADATA": METADATA,
        f"{info}/WHEEL": b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    digests = {
        name: base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        for name, data in files.items()
    }
    rows = [f"{name},sha256={digests[name]},{len(data)}" for name, data in files.items()]
    files[f"{info}/RECORD"] = ("\n".join([*rows, f"{info}/RECORD,,"]) + "\n").encode()
    with zipfile.ZipFile(agents.root / WHEEL, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    wheel = (agents.root / WHEEL).read_bytes()
    page = (
        f'<a href="/files/{WHEEL}#sha256={hashlib.sha256(wheel).hexdigest()}" '
        f'data-core-metadata="sha256={hashlib.sha256(METADATA).hexdigest()}">{WHEEL}</a>'
    ).encode()
    served = {"/simple/claude-agent-sdk/": page, f"/files/{WHEEL}": wheel, f"/files/{WHEEL}.metadata": METADATA}
    asked: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            asked.append(self.path)
            data = served.get(self.path)
            if data is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html" if data is page else "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    agents.index = f"http://127.0.0.1:{server.server_port}/simple"
    try:
        yield asked
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def _downloads(requests: list[str]) -> int:
    return requests.count(f"/files/{WHEEL}")


async def test_a_real_start_after_the_update_downloads_no_sdk(agents: Agents, requests: list[str]) -> None:
    _fill(agents)
    assert _downloads(requests) == 1
    requests.clear()

    async with agents.client() as started:
        assert started.last_ready is not None
        assert not _uses_shared(agents, started)
        assert "--offline" in started.command

    assert _downloads(requests) == 0
    assert not agents.shared.exists()


async def test_a_new_agent_downloads_into_the_shared_cache_and_the_next_one_finds_it(
    agents: Agents, requests: list[str]
) -> None:
    for name in ("a1", "a2"):
        async with agents.client(name) as started:
            assert _uses_shared(agents, started)

    assert _downloads(requests) == 1
    assert not list(agents.own().rglob("claude_agent_sdk*"))
