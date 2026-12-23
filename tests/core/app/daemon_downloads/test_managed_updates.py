"""Focused tests for daemon-managed update proxy isolation and download routing."""

from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import os
from pathlib import Path
import socket
import subprocess
import threading
from typing import Any

import pytest

from mobe.cli.commands.common import daemon_start
from mobe.cli.commands.common.services import get_services
from mobe.cli.runtime import entry
from mobe.core.app.autoupdate import (
    AUTOUPDATE_CHILD_ENV,
    AUTOUPDATE_TRIGGER_ENV,
    InProcessAutoUpdateScheduler,
)
from mobe.core.app.configuration.daemon_proxy import DaemonProxy, ProxyUnavailableError
from mobe.core.app.updates import channel, installation
from mobe.core.app.updates.environment import AUTOUPDATE_RUN_ID_ENV
from mobe.kernel import ipc_errors, manysys, secure_private_directory

LOOPBACK_V4 = str(ipaddress.IPv4Address(0x7F000001))
WHEEL_NAME = "mobe-0.9.1-py3-none-manylinux_2_17_x86_64.whl"
WHEEL_BODY = b"synthetic-wheel-payload"
WHEEL_SHA = hashlib.sha256(WHEEL_BODY).hexdigest()
MANIFEST_BODY = f"{WHEEL_SHA}  {WHEEL_NAME}\n".encode("utf-8")
_PROXY_KEYS = (
    "HTTP_PROXY",
    "http_proxy",
    "HTTPS_PROXY",
    "https_proxy",
    "ALL_PROXY",
    "all_proxy",
    "NO_PROXY",
    "no_proxy",
    "MOBE_PROXY",
    "mobe_proxy",
    AUTOUPDATE_CHILD_ENV,
    AUTOUPDATE_TRIGGER_ENV,
    AUTOUPDATE_RUN_ID_ENV,
)


def _private_home(tmp_path: Path, name: str = "home") -> Path:
    return secure_private_directory(tmp_path / name, create=True, mode=0o700)


def _clear_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _PROXY_KEYS:
        monkeypatch.delenv(key, raising=False)


class _LoopbackHttpServer:
    def __init__(self, routes: dict[str, tuple[int, dict[str, str], bytes]]) -> None:
        self.routes = routes
        self.requests: list[tuple[str, str, str | None]] = []
        owner = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return None

            def do_GET(self) -> None:
                self.close_connection = True
                owner.requests.append(
                    (self.command, self.path, self.headers.get("Host"))
                )
                status, raw_headers, body = owner.routes.get(
                    self.path, (404, {}, b"missing")
                )
                headers = dict(raw_headers)
                self.send_response(status, headers.pop("_reason", "OK"))
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Connection", "close")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

        self._server = ThreadingHTTPServer((LOOPBACK_V4, 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def __enter__(self) -> _LoopbackHttpServer:
        self._thread.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


def test_scheduler_projects_per_job_snapshot_scrubs_ambient_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_proxy_env(monkeypatch)
    monkeypatch.setattr(manysys, "system_proxy_settings", lambda: {})
    home = _private_home(tmp_path)
    proxy = DaemonProxy.for_home(home, environ={})
    proxy.set(
        expected_revision=0,
        mode="custom",
        endpoint="http://proxy.example:8080",
        no_proxy=["skip.example"],
    )
    for key, val in (
        ("HTTPS_PROXY", "http://alice:secret@ambient.example:3128"),
        ("HTTP_PROXY", "http://ambient.example:3128"),
        ("NO_PROXY", "ambient-skip.example"),
    ):
        monkeypatch.setenv(key, val)
    before_env, captured = dict(os.environ), []

    def runner(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured.append(dict(kwargs["env"]))
        return subprocess.CompletedProcess(command, 0, '{"ok":true}\n', "")

    scheduler = InProcessAutoUpdateScheduler(
        state_dir=tmp_path / "state", runner=runner, mobe_home=home
    )
    scheduler._execute("schedule")
    assert dict(os.environ) == before_env
    job_env = captured[0]
    assert (
        job_env[AUTOUPDATE_CHILD_ENV] == "1"
        and job_env["MOBE_PROXY"] == "http://proxy.example:8080"
    )
    assert (
        "skip.example" in job_env["NO_PROXY"]
        and job_env["NO_PROXY"] == job_env["no_proxy"]
    )
    assert "ambient-skip.example" not in job_env["NO_PROXY"]
    assert all(
        k not in job_env
        for k in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY")
    )

    proxy.set(expected_revision=1, mode="off", no_proxy=[])
    scheduler._execute("schedule")
    assert captured[1]["MOBE_PROXY"] == "direct" and "HTTPS_PROXY" not in captured[1]

    proxy.set(expected_revision=2, mode="auto", no_proxy=[])
    with pytest.raises(ProxyUnavailableError) as exc_info:
        scheduler._execute("schedule")
    assert "secret" not in str(exc_info.value) and "ambient.example" not in str(
        exc_info.value
    )
    (home / "daemon-proxy.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ProxyUnavailableError):
        scheduler._execute("schedule")
    assert len(captured) == 2


def test_managed_channel_uses_proxy_redirects_sha_and_no_direct_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_proxy_env(monkeypatch)
    real_getaddrinfo = socket.getaddrinfo
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda h, *a, **kw: (
            (_ for _ in ()).throw(OSError())
            if isinstance(h, str) and h.endswith(".example")
            else real_getaddrinfo(h, *a, **kw)
        ),
    )
    base = "http://channel.example"
    manifest_url, redirected = (
        f"{base}/wheel/stable/SHA256SUMS",
        f"{base}/wheel/stable/SHA256SUMS.final",
    )
    wheel_url = f"{base}/wheel/stable/{WHEEL_NAME}"
    routes = {
        manifest_url: (302, {"Location": "/wheel/stable/SHA256SUMS.final"}, b""),
        redirected: (200, {}, MANIFEST_BODY),
        wheel_url: (200, {}, WHEEL_BODY),
        f"{base}/wheel/bad/SHA256SUMS": (
            302,
            {"Location": "http://other.example/SHA256SUMS"},
            b"",
        ),
        f"{base}/wheel/fail/SHA256SUMS": (502, {"_reason": "secret-banner"}, b""),
    }
    with _LoopbackHttpServer(routes) as proxy_srv:
        env = {
            AUTOUPDATE_CHILD_ENV: "1",
            "MOBE_PROXY": proxy_srv.url,
            "NO_PROXY": "bypass.example",
            "no_proxy": "bypass.example",
            "MOBE_DL_BASE": base,
        }
        wheel = channel.resolve_channel_wheel(
            "stable", environ=env, system="Linux", machine="x86_64"
        )
        assert (
            wheel.sha256 == WHEEL_SHA
            and channel.download_wheel(wheel, tmp_path, environ=env).read_bytes()
            == WHEEL_BODY
        )
        assert [path for _, path, _ in proxy_srv.requests] == [
            manifest_url,
            redirected,
            wheel_url,
        ]
        lower_snap = channel.managed_child_proxy_snapshot(
            {
                AUTOUPDATE_CHILD_ENV: "1",
                "MOBE_PROXY": proxy_srv.url,
                "no_proxy": "lower.example",
            }
        )
        assert (
            lower_snap is not None
            and lower_snap.bypasses("lower.example")
            and not lower_snap.bypasses("channel.example")
        )
        with pytest.raises(channel.UpdateProbeError, match="redirect"):
            channel.fetch_manifest("bad", environ=env)
        with pytest.raises(channel.UpdateProbeError) as fail_exc:
            channel.fetch_manifest("fail", environ=env)
        assert "secret-banner" not in str(fail_exc.value) and proxy_srv.url not in str(
            fail_exc.value
        )
        bad_dir = tmp_path / "bad"
        bad_dir.mkdir()
        with pytest.raises(channel.UpdateProbeError, match="SHA-256 mismatch"):
            channel.download_wheel(
                channel.ChannelWheel(
                    "stable", wheel_url, WHEEL_NAME, "0" * 64, "0.9.1"
                ),
                bad_dir,
                environ=env,
            )
        assert list(bad_dir.iterdir()) == []
    with pytest.raises(channel.UpdateProbeError) as down_exc:
        channel.fetch_manifest("stable", environ=env)
    assert proxy_srv.url not in str(down_exc.value)


@pytest.mark.parametrize("asset", ["manifest", "wheel"])
def test_channel_http_failure_does_not_keep_the_proxy_response(tmp_path, asset):
    path = "/wheel/stable/" + ("SHA256SUMS" if asset == "manifest" else WHEEL_NAME)
    with _LoopbackHttpServer({path: (502, {"_reason": "private-banner"}, b"")}) as server:
        env = {AUTOUPDATE_CHILD_ENV: "1", "MOBE_PROXY": "direct", "MOBE_DL_BASE": server.url}
        with pytest.raises(channel.UpdateProbeError, match="HTTP 502") as caught:
            if asset == "manifest":
                channel.fetch_manifest("stable", environ=env, system="Linux")
            else:
                wheel = channel.ChannelWheel("stable", server.url + path, WHEEL_NAME, WHEEL_SHA, "0.9.1")
                channel.download_wheel(wheel, tmp_path, environ=env)
        assert len(server.requests) == 1
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert "private-banner" not in str(caught.value)


def test_managed_channel_off_loopback_fail_closed_and_unmarked_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_proxy_env(monkeypatch)
    direct_routes = {
        "/wheel/stable/SHA256SUMS": (200, {}, MANIFEST_BODY),
        f"/wheel/stable/{WHEEL_NAME}": (200, {}, WHEEL_BODY),
    }
    with (
        _LoopbackHttpServer(direct_routes) as direct_srv,
        _LoopbackHttpServer({}) as trap_proxy,
    ):
        monkeypatch.setattr(
            "urllib.request.getproxies", lambda: {"http": trap_proxy.url}
        )
        monkeypatch.setenv("HTTP_PROXY", trap_proxy.url)
        direct_env = {
            AUTOUPDATE_CHILD_ENV: "1",
            "MOBE_PROXY": "direct",
            "NO_PROXY": "localhost",
            "no_proxy": "localhost",
            "MOBE_DL_BASE": direct_srv.url,
        }
        wheel = channel.resolve_channel_wheel(
            "stable", environ=direct_env, system="Linux", machine="x86_64"
        )
        assert (
            channel.download_wheel(wheel, tmp_path, environ=direct_env).read_bytes()
            == WHEEL_BODY
        )
        channel.fetch_manifest(
            "stable", environ={**direct_env, "MOBE_PROXY": trap_proxy.url}
        )
        assert trap_proxy.requests == []
        for bad_env in (
            {AUTOUPDATE_CHILD_ENV: "1", "MOBE_DL_BASE": direct_srv.url},
            {
                AUTOUPDATE_CHILD_ENV: "1",
                "MOBE_PROXY": "http://bob:pw@proxy.example:8080",
                "MOBE_DL_BASE": direct_srv.url,
            },
        ):
            with pytest.raises(channel.UpdateProbeError) as exc_info:
                channel.fetch_manifest("stable", environ=bad_env)
            assert "pw" not in str(exc_info.value) and "proxy.example" not in str(
                exc_info.value
            )
        assert trap_proxy.requests == []
        monkeypatch.delenv("HTTP_PROXY", raising=False)
        monkeypatch.setattr("urllib.request.getproxies", lambda: {})
        assert (
            channel.fetch_manifest(
                "stable",
                environ={
                    "MOBE_PROXY": "http://broken.example:1",
                    "MOBE_DL_BASE": direct_srv.url,
                },
            )
            == MANIFEST_BODY.decode()
        )


def test_restart_and_daemon_launch_strip_job_only_proxy_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_proxy_env(monkeypatch)
    home = _private_home(tmp_path)
    (home / "node-id").write_text("synthetic-node\n", encoding="utf-8")
    for key, val in (
        ("MOBE_HOME", str(home)),
        ("HARNESS_STATE_DIR", str(tmp_path / "state")),
        (AUTOUPDATE_CHILD_ENV, "1"),
        (AUTOUPDATE_TRIGGER_ENV, "schedule"),
        (AUTOUPDATE_RUN_ID_ENV, "fixture-run"),
        ("MOBE_PROXY", "http://proxy.example:8080"),
        ("NO_PROXY", "job-only.example"),
        ("no_proxy", "job-only.example"),
    ):
        monkeypatch.setenv(key, val)
    seen: list[dict[str, str]] = []

    class _FakePopen:
        pid = 5151

        def __init__(self, _argv: list[str], **kwargs: Any) -> None:
            seen.append(dict(kwargs["env"]))

        def poll(self) -> None:
            return None

    monkeypatch.setattr(subprocess, "Popen", _FakePopen)
    assert installation.spawn_pending_restart(tmp_path / "state") == 5151
    assert all(
        k not in seen[0]
        for k in (
            AUTOUPDATE_CHILD_ENV,
            AUTOUPDATE_TRIGGER_ENV,
            AUTOUPDATE_RUN_ID_ENV,
            "MOBE_PROXY",
            "NO_PROXY",
            "no_proxy",
        )
    )
    services = get_services()
    assert services.runtime is entry.runtime
    monkeypatch.setattr(daemon_start.subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(
        services,
        "_daemon_probe",
        lambda **_kw: (_ for _ in ()).throw(ipc_errors.DaemonUnavailableError("down")),
    )
    monkeypatch.setattr(
        services, "_wait_for_daemon", lambda **_kw: {"running": True, "pid": 9}
    )
    services._launch_daemon_process_locked(ready_timeout=1.0, listen=None, connect=None)
    assert all(
        k not in seen[1]
        for k in (
            AUTOUPDATE_CHILD_ENV,
            AUTOUPDATE_TRIGGER_ENV,
            AUTOUPDATE_RUN_ID_ENV,
            "MOBE_PROXY",
            "NO_PROXY",
            "no_proxy",
        )
    )
    monkeypatch.delenv(AUTOUPDATE_CHILD_ENV)
    monkeypatch.setenv("HTTPS_PROXY", "http://operator.example:8080")
    services._launch_daemon_process_locked(ready_timeout=1.0, listen=None, connect=None)
    assert (
        "MOBE_PROXY" not in seen[2]
        and seen[2]["HTTPS_PROXY"] == "http://operator.example:8080"
        and seen[2]["NO_PROXY"] == "job-only.example"
    )


def test_installer_inherits_the_saved_route_at_job_start(tmp_path, monkeypatch):
    from mobe.core.app.updates import uv_install_environment

    home = _private_home(tmp_path)
    settings = DaemonProxy.for_home(home, environ={})
    scheduler = InProcessAutoUpdateScheduler(state_dir=home / "state", mobe_home=home)
    endpoint = "http://proxy.example:8080"
    settings.set(
        expected_revision=0, mode="custom", endpoint=endpoint, no_proxy=["skip.example"]
    )
    monkeypatch.setenv("MOBE_PROXY", "direct")
    first = scheduler._child_environment("manual")
    settings.set(expected_revision=1, mode="off", no_proxy=[])
    second = scheduler._child_environment("schedule")
    installer = uv_install_environment(first)
    assert installer["HTTPS_PROXY"] == installer["HTTP_PROXY"] == endpoint
    assert "skip.example" in installer["NO_PROXY"].split(",")
    assert second["MOBE_PROXY"] == "direct"
    assert "HTTPS_PROXY" not in uv_install_environment(second)
    (home / "daemon-proxy.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ProxyUnavailableError):
        scheduler._child_environment("manual")
