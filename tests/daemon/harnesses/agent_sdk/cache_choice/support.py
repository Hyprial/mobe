"""A real uv against a loopback package index that serves one small stand-in SDK wheel."""

from __future__ import annotations

import base64
import hashlib
import http.server
import shutil
import subprocess
import threading
import time
import zipfile
from pathlib import Path

from mobe.core.edge.adapters.harness.agent_sdk import AGENT_SDK_VERSION, IsolatedAgentSdkClient
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.kernel import HarnessLaunchSpec

WHEEL = f"claude_agent_sdk-{AGENT_SDK_VERSION}-py3-none-any.whl"
_METADATA = f"Metadata-Version: 2.1\nName: claude-agent-sdk\nVersion: {AGENT_SDK_VERSION}\n"
_SDK = """
class ClaudeAgentOptions:
    def __init__(self, **kwargs):
        pass

class ClaudeSDKClient:
    def __init__(self, options):
        self.options = options

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

class ResultMessage:
    pass
"""


def write_wheel(directory: Path, *, padding: int = 0, source: str = _SDK) -> Path:
    """Write the stand-in wheel; ``padding`` stored bytes make its download long enough to observe."""

    info = f"claude_agent_sdk-{AGENT_SDK_VERSION}.dist-info"
    files = {
        "claude_agent_sdk/__init__.py": source.encode(),
        "claude_agent_sdk/_bundled/claude": b"stand-in Claude executable",
        "claude_agent_sdk/padding.bin": b"\0" * padding,
        f"{info}/METADATA": _METADATA.encode(),
        f"{info}/WHEEL": b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    rows = [
        f"{name},sha256={base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()},{len(data)}"
        for name, data in files.items()
    ]
    files[f"{info}/RECORD"] = ("\n".join([*rows, f"{info}/RECORD,,"]) + "\n").encode()
    wheel = directory / WHEEL
    with zipfile.ZipFile(wheel, "w", zipfile.ZIP_STORED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return wheel


class Index:
    """Loopback package index; ``requests`` lists every path asked for.

    While ``hold`` is set, a wheel download sends its first half and then
    waits, which is what a slow network looks like to uv. While ``gone`` is
    set, the wheel cannot be downloaded; with ``hold`` the refusal waits too.
    """

    def __init__(self, wheel: Path) -> None:
        self.requests: list[str] = []
        self.hold = threading.Event()
        self.gone = threading.Event()
        self.released = threading.Event()
        index = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def do_GET(self) -> None:
                index.requests.append(self.path)
                data, slow = wheel.read_bytes(), False
                metadata = _METADATA.encode()
                if self.path.startswith("/simple/claude-agent-sdk"):
                    data = (
                        f'<a href="/files/{WHEEL}#sha256={hashlib.sha256(data).hexdigest()}" '
                        f'data-core-metadata="sha256={hashlib.sha256(metadata).hexdigest()}">{WHEEL}</a>'
                    ).encode()
                elif self.path == f"/files/{WHEEL}.metadata":
                    data = metadata
                elif self.path == f"/files/{WHEEL}" and not index.gone.is_set():
                    slow = index.hold.is_set()
                else:
                    if index.hold.is_set() and self.path == f"/files/{WHEEL}":
                        index.released.wait(30)
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html" if "/simple/" in self.path else "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                half = len(data) // 2 if slow else len(data)
                try:
                    self.wfile.write(data[:half])
                    if slow:
                        self.wfile.flush()
                        index.released.wait(30)
                        self.wfile.write(data[half:])
                except OSError:
                    pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}/simple"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self.released.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)

    @property
    def downloads(self) -> int:
        return self.requests.count(f"/files/{WHEEL}")


class ExitedCheck:
    """A check process that has already ended with ``code``."""

    pid = 4321

    def __init__(self, code: int) -> None:
        self.code = code

    async def wait(self) -> int:
        return self.code


class SlowToStop:
    """A process group that is seen as stopped only ``seconds`` after it was signalled."""

    stop_requested = False

    def __init__(self, *, seconds: float, refuses: bool = False) -> None:
        self.seconds, self.refuses, self.seen_stopped = seconds, refuses, False
        self._signalled = float("-inf")

    def register(self, pid: int) -> None:
        if self.refuses:
            raise ConnectionError("cannot establish Claude SDK process identity")

    def signal(self, pid: int, signum: int) -> None:
        self._signalled = time.monotonic()

    def stopped(self) -> bool:
        self.seen_stopped = time.monotonic() - self._signalled >= self.seconds
        return self.seen_stopped


class Log:
    """The worker log, kept in memory."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, object]]] = []

    def info(self, event: str, **fields: object) -> None:
        self.events.append((event, fields))

    def log(self, level: str, event: str, **fields: object) -> None:
        self.events.append((event, fields))

    @property
    def sources(self) -> list[object]:
        return [fields["source"] for event, fields in self.events if event == "worker.sdk_cache"]


class Rig:
    """One MOBE_HOME with Agents that each have their own XDG cache."""

    def __init__(self, root: Path, index: Index) -> None:
        uv = shutil.which("uv")
        assert uv is not None
        self.root, self.index, self.uv = root, index, uv
        self.uv_of: dict[str, str] = {}
        self.home = root / "mobe home"
        self.shared = self.home / "state" / "xdg" / "cache" / "uv"

    def own(self, name: str) -> Path:
        return self.root / "agents" / name / "cache" / "uv"

    def environment(self, name: str) -> dict[str, str]:
        agent = self.root / "agents" / name
        agent.mkdir(parents=True, exist_ok=True)
        return {
            "HOME": str(agent),
            "USERPROFILE": str(agent),
            "LOCALAPPDATA": str(agent / "local"),
            "XDG_CACHE_HOME": str(agent / "cache"),
            "XDG_CONFIG_HOME": str(agent / "config"),
            "XDG_DATA_HOME": str(agent / "data"),
            "UV_DEFAULT_INDEX": self.index.url,
        }

    def client(self, name: str = "a1", *, uv: str | None = None, **options: object) -> IsolatedAgentSdkClient:
        self.log = Log()
        return IsolatedAgentSdkClient(
            HarnessLaunchSpec(harness="claude", name=name, headless=True, cwd=str(self.root)),
            worker_channel=build_worker_channel(
                actor=f"agent:worker:node:{name}", session_ref=f"session-{name}",
                mobe_home=self.home, state_dir=self.root / "state",
            ),
            env=self.environment(name),
            uv_executable=uv or self.uv,
            logger=self.log,
            **options,
        )

    def fill(self, name: str = "a1", *, shared: bool = False) -> None:
        """Download the SDK the way a start does: 0.5.6.2 into the Agent's own cache, dev into the shared one."""

        command = list(self.client(name).command)
        if not shared:
            at = command.index("--cache-dir")
            del command[at : at + 2]
        subprocess.run([*command, "--probe"], env=self.client(name)._env, check=True, capture_output=True, timeout=60)
        self.index.requests.clear()
