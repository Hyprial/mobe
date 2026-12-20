"""Exercise the install subprocess against a loopback-only slow dependency."""

import io
import os
import shutil
import socket
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from zipfile import ZipFile

import pytest

from mobe.core.app import updates
from mobe.core.app.autoupdate import AUTOUPDATE_CHILD_ENV

DEPENDENCY = "/delay_dep-1-py3-none-any.whl"
REMOTE_URL = f"http://dependency.invalid{DEPENDENCY}"


def _wheel(name, dependency=""):
    data = io.BytesIO()
    info = f"{name}-1.dist-info/"
    files = {
        f"{name}.py": "def main():\n    return 0\n",
        f"{info}WHEEL": "Wheel-Version: 1.0\nGenerator: fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{info}METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: 1\n{dependency}\n",
        f"{info}entry_points.txt": f"[console_scripts]\n{name} = {name}:main\n",
    }
    files[f"{info}RECORD"] = "".join(f"{p},,\n" for p in [*files, f"{info}RECORD"])
    with ZipFile(data, "w") as archive:
        for part, value in files.items():
            archive.writestr(part, value)
    return data.getvalue()


@pytest.fixture(scope="module", autouse=True)
def warm_local_resolver():
    socket.getaddrinfo("localhost", 80, type=socket.SOCK_STREAM)


@pytest.fixture
def slow_dependency():
    body = _wheel("delay_dep")
    starts = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_HEAD(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "none")
            self.send_header("Content-Type", "application/octet-stream")
            self.end_headers()

        def do_GET(self):
            if self.path not in (DEPENDENCY, REMOTE_URL):
                self.send_error(404)
                return
            self.do_HEAD()
            self.wfile.write(body[:8])
            self.wfile.flush()
            starts.append(self.path)
            time.sleep(2)
            try:
                self.wfile.write(body[8:])
            except OSError:
                return

    with ThreadingHTTPServer(("localhost", 0), Handler) as server:
        server.daemon_threads = False
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://localhost:{server.server_port}", starts
        finally:
            server.shutdown()
            thread.join(timeout=3)
            assert not thread.is_alive()


@pytest.mark.parametrize("read_limit,expected_timeout", [("1", True), ("5", False)])
@pytest.mark.parametrize("proxied", [False, True], ids=["loopback", "proxy"])
def test_uv_child_reads_a_slow_body_within_its_own_limit(
    tmp_path, slow_dependency, read_limit, expected_timeout, proxied
):
    uv = shutil.which("uv")
    assert uv, "the test requires the project uv executable"
    endpoint, starts = slow_dependency
    url = REMOTE_URL if proxied else endpoint + DEPENDENCY
    package = tmp_path / "slow_fixture-1-py3-none-any.whl"
    package.write_bytes(_wheel("slow_fixture", f"Requires-Dist: delay-dep @ {url}\n"))
    isolated = {
        "PATH": os.defpath,
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "UV_CACHE_DIR": str(tmp_path / "cache"),
        "UV_TOOL_DIR": str(tmp_path / "tools"),
        "UV_TOOL_BIN_DIR": str(tmp_path / "bin"),
        "UV_HTTP_TIMEOUT": read_limit,
        "UV_HTTP_RETRIES": "0",
        "UV_NO_CONFIG": "1",
        "UV_NO_INDEX": "1",
        "UV_NO_CACHE": "1",
        "UV_PYTHON_DOWNLOADS": "never",
        "NO_PROXY": "localhost",
        "no_proxy": "localhost",
        AUTOUPDATE_CHILD_ENV: "1",
        "MOBE_PROXY": endpoint if proxied else "http://localhost:1",
    }
    if "SYSTEMROOT" in os.environ:
        isolated["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    child = updates.uv_install_environment(isolated)
    assert child["HTTPS_PROXY"] == isolated["MOBE_PROXY"]
    assert child["UV_HTTP_TIMEOUT"] == read_limit
    result = subprocess.run(
        [uv, "tool", "install", "--force", "--python", sys.executable, str(package)],
        env=child,
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=25,
    )
    assert set(starts) == {REMOTE_URL if proxied else DEPENDENCY}
    if expected_timeout:
        assert len(starts) == 1
        assert result.returncode != 0
        assert any(word in result.stderr.lower() for word in (b"timeout", b"timed out"))
    else:
        assert result.returncode == 0
