"""Disposable HTTP wheel tracks and build inputs shared by upgrade scenarios."""

from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from urllib.parse import unquote

from .probe_support import free_tcp_endpoint
from .versions import write_project_version


def loopback_host() -> str:
    """Return the shared loopback host parsed from free_tcp_endpoint()."""

    return free_tcp_endpoint().removeprefix("tcp/").rsplit(":", 1)[0]


class LoopbackWheelChannel:
    """Minimal loopback HTTP server for /wheel/<track>/SHA256SUMS and wheels."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._manifests: dict[str, str] = {}
        self._wheels: dict[str, dict[str, Path]] = {}
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        if self._server is None:
            raise RuntimeError("LoopbackWheelChannel is not running")
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def publish(
        self,
        track: str,
        wheel_path: Path,
        *,
        digest_override: str | None = None,
    ) -> str:
        digest = (
            digest_override.lower()
            if digest_override is not None
            else wheel_digest(wheel_path)
        )
        with self._lock:
            self._manifests[track] = f"{digest}  {wheel_path.name}\n"
            self._wheels[track] = {wheel_path.name: wheel_path}
        return digest

    def unpublish(self, track: str) -> None:
        with self._lock:
            self._manifests.pop(track, None)
            self._wheels.pop(track, None)

    def _lookup(self, raw_path: str) -> tuple[int, str, bytes | Path]:
        path = raw_path.split("?", 1)[0]
        parts = [segment for segment in path.split("/") if segment]
        with self._lock:
            if len(parts) != 3 or parts[0] != "wheel":
                return 404, "text/plain; charset=utf-8", b"not found\n"
            track, asset = parts[1], unquote(parts[2])
            if asset == "SHA256SUMS":
                manifest = self._manifests.get(track)
                if manifest is None:
                    return 404, "text/plain; charset=utf-8", b"missing track\n"
                return 200, "text/plain; charset=utf-8", manifest.encode("utf-8")
            body = self._wheels.get(track, {}).get(asset)
            if body is None:
                return 404, "text/plain; charset=utf-8", b"missing wheel\n"
            return 200, "application/octet-stream", body

    def __enter__(self) -> LoopbackWheelChannel:
        channel = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                status, content_type, body = channel._lookup(self.path)
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                size = body.stat().st_size if isinstance(body, Path) else len(body)
                self.send_header("Content-Length", str(size))
                self.end_headers()
                if isinstance(body, Path):
                    with body.open("rb") as stream:
                        shutil.copyfileobj(stream, self.wfile)
                else:
                    self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                del format, args

        self._server = ThreadingHTTPServer((loopback_host(), 0), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="mobe-e2e005-channel",
            daemon=True,
        )
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None


def run(
    *command: str | Path,
    env: dict[str, str],
    cwd: Path | None = None,
) -> str:
    rendered = [str(item) for item in command]
    result = subprocess.run(
        rendered,
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        timeout=1800,
        check=False,
    )
    if result.returncode != 0:
        tail = (result.stderr or result.stdout)[-2000:]
        raise AssertionError(
            f"command failed ({result.returncode}): {' '.join(rendered)}\n{tail}"
        )
    return result.stdout


def wheel_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build_wheel(
    uv: str,
    seed: Path,
    out_dir: Path,
    env: dict[str, str],
) -> tuple[Path, str]:
    """Build a disposable scenario wheel, keeping the release tag policy in CI."""

    out_dir.mkdir(parents=True, exist_ok=True)
    build_env = env.copy()
    flag = "MOBE_BUILD_ALLOW_GLIBC_RAISE"
    build_env.pop(flag, None)
    markers = ("CI", "GITHUB_ACTIONS", "FORGEJO_ACTIONS", "MOBE_BUILD_SOURCE_REMOTE")
    if (
        sys.platform == "linux"
        and os.environ.get(flag) == "1"
        and not any(key in os.environ or key in env for key in markers)
    ):
        build_env[flag] = "1"
    run(uv, "build", "--wheel", "--python", sys.executable, "--out-dir", out_dir, seed, env=build_env)
    built = sorted(out_dir.glob("mobe-*.whl"))
    if len(built) != 1:
        raise AssertionError(f"expected one wheel in {out_dir}, found {built}")
    wheel = built[0]
    return wheel, wheel_digest(wheel)


def build_channel_wheels(
    source: Path,
    initial: str,
    upgraded: str,
    root: Path,
    uv: str,
    env: dict[str, str],
) -> tuple[tuple[Path, str], tuple[Path, str]]:
    """Build disposable initial and upgraded wheels from a clean clone."""

    seed = root / "seed"
    run("git", "clone", "--no-local", "--depth=1", "--no-tags", source, seed, env=env)
    run("git", "checkout", "-B", "dev", "HEAD", env=env, cwd=seed)
    run("git", "config", "user.name", "mobe uv contract", env=env, cwd=seed)
    run(
        "git", "config", "user.email", "mobe-uv-contract@example.invalid",
        env=env, cwd=seed,
    )
    write_project_version(seed / "pyproject.toml", initial)
    run("git", "add", "-u", env=env, cwd=seed)
    run("git", "commit", "-m", "test: seed disposable old version", env=env, cwd=seed)
    initial_wheel = build_wheel(uv, seed, root / "wheels" / "initial", env)

    write_project_version(seed / "pyproject.toml", upgraded, expected=initial)
    run("git", "add", "-u", env=env, cwd=seed)
    run("git", "commit", "-m", "test: seed disposable upgraded version", env=env, cwd=seed)
    upgraded_wheel = build_wheel(uv, seed, root / "wheels" / "upgraded", env)
    return initial_wheel, upgraded_wheel
