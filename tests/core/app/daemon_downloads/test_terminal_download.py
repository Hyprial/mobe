"""Focused offline tests for managed pinned hc downloads and proxy route redaction."""

from __future__ import annotations

import hashlib
import io
import ipaddress
import os
import socket
import tarfile
import tempfile
import threading
import urllib.error
import zipfile
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

import pytest

from mobe.core.app.configuration.daemon_proxy import DaemonProxy
from mobe.core.app.terminals.acquisition import (
    HcAcquisitionError,
    HcLock,
    HcTargetSpec,
    download_hc_archive,
    ensure_pinned_hc_installed,
)
from mobe.core.app.terminals.supervisor.supervisor import PrivateCoreSupervisor
from mobe.core.edge.adapters.transport.network.proxy_route import (
    proxy_opener,
    url_opener,
)
from mobe.kernel import host_hc_release_target, manysys, secure_private_directory

LOOPBACK_V4 = str(ipaddress.IPv4Address(0x7F000001))
PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "http_proxy",
    "HTTPS_PROXY",
    "https_proxy",
    "ALL_PROXY",
    "all_proxy",
    "MOBE_PROXY",
)


def _archive(target: str, payload: bytes) -> bytes:
    buf = io.BytesIO()
    if target == "windows-x86_64":
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("herdr-core.exe", payload)
        return buf.getvalue()
    name = (
        "Herdr Core.app/Contents/MacOS/herdr-core"
        if target.startswith("macos-")
        else "herdr-core"
    )
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo(name)
        info.mode, info.size = 0o755, len(payload)
        tf.addfile(info, io.BytesIO(payload))
    return buf.getvalue()


def _spec(url: str, body: bytes) -> HcTargetSpec:
    return HcTargetSpec(
        url=url, sha256=hashlib.sha256(body).hexdigest(), size=len(body)
    )


def _lock(version: str, target: str, url: str, body: bytes) -> HcLock:
    return HcLock(version=version, generation=1, targets={target: _spec(url, body)})


@contextmanager
def _http_server(
    payloads: dict[str, bytes],
) -> Iterator[tuple[tuple[str, int], list[tuple[str, str]]]]:
    recorded: list[tuple[str, str]] = []

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return None

        def do_GET(self) -> None:
            recorded.append(("GET", self.path))
            body = payloads.get(self.path)
            if body is None:
                self.send_response(404, "missing-secret-banner")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_CONNECT(self) -> None:
            recorded.append(("CONNECT", self.path))
            self.send_response(502, "secret-proxy-banner")
            self.end_headers()

    server = ThreadingHTTPServer((LOOPBACK_V4, 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address, recorded
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def _patch_dns(monkeypatch: pytest.MonkeyPatch, alias_ip: str | None = None) -> None:
    original = socket.getaddrinfo

    def _resolve(host: object, *args: object, **kwargs: object) -> Any:
        if host == "remote.example":
            raise socket.gaierror("synthetic remote host")
        if alias_ip is not None and host == "local-alias.example":
            return original(alias_ip, *args, **kwargs)
        return original(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", _resolve)


def test_managed_download_routes_custom_off_and_per_job_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body_v1, body_v2 = (
        _archive("linux-x86_64", b"hc-v1"),
        _archive("linux-x86_64", b"hc-v2"),
    )
    with (
        _http_server({"/v2.tar.gz": body_v2}) as ((dhost, dport), drec),
        _http_server({"http://remote.example/v1.tar.gz": body_v1}) as (
            (phost, pport),
            prec,
        ),
    ):
        _patch_dns(monkeypatch, alias_ip=dhost)
        home = secure_private_directory(tmp_path / "home", create=True)
        monkeypatch.setattr(
            manysys,
            "system_proxy_settings",
            lambda: {"https": f"http://{phost}:{pport}"},
        )
        monkeypatch.setenv("HTTP_PROXY", f"http://{dhost}:{dport}")
        monkeypatch.setenv("NO_PROXY", "*")
        monkeypatch.setenv("no_proxy", "*")
        env_before = dict(os.environ)
        settings = DaemonProxy.for_home(home, environ={})
        settings.set(
            expected_revision=0,
            mode="custom",
            endpoint=f"http://{phost}:{pport}",
            no_proxy=[],
        )
        exe_v1 = ensure_pinned_hc_installed(
            home,
            target="linux-x86_64",
            lock=_lock(
                "0.1.1", "linux-x86_64", "http://remote.example/v1.tar.gz", body_v1
            ),
            environ={},
            sleep=lambda _: None,
        )
        assert (
            exe_v1.read_bytes() == b"hc-v1"
            and prec == [("GET", "http://remote.example/v1.tar.gz")]
            and drec == []
            and dict(os.environ) == env_before
        )
        settings.set(expected_revision=1, mode="off", no_proxy=[])
        exe_v2 = ensure_pinned_hc_installed(
            home,
            target="linux-x86_64",
            lock=_lock(
                "0.1.2",
                "linux-x86_64",
                f"http://local-alias.example:{dport}/v2.tar.gz",
                body_v2,
            ),
            environ={"HTTPS_PROXY": f"http://{phost}:{pport}"},
            sleep=lambda _: None,
        )
        assert (
            exe_v2.read_bytes() == b"hc-v2"
            and drec == [("GET", "/v2.tar.gz")]
            and len(prec) == 1
        )


def test_cached_and_injected_opener_paths_skip_daemon_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = secure_private_directory(tmp_path / "home", create=True)
    (home / "daemon-proxy.json").write_text("{corrupt", encoding="utf-8")
    (home / "daemon-proxy.json").chmod(0o600)
    monkeypatch.setattr(
        DaemonProxy,
        "for_home",
        classmethod(
            lambda cls, *_a, **_kw: (_ for _ in ()).throw(AssertionError("proxy read"))
        ),
    )
    body = _archive("linux-x86_64", b"injected-hc")
    lock = _lock("0.1.3", "linux-x86_64", "https://remote.example/hc.tar.gz", body)
    installed = ensure_pinned_hc_installed(
        home,
        target="linux-x86_64",
        lock=lock,
        opener=lambda *_a, **_kw: io.BytesIO(body),
    )
    assert (
        installed.read_bytes() == b"injected-hc"
        and ensure_pinned_hc_installed(home, target="linux-x86_64", lock=lock)
        == installed
    )


def test_helper_http_refusal_does_not_retain_the_proxy_response(tmp_path, monkeypatch):
    _patch_dns(monkeypatch)
    home = secure_private_directory(tmp_path / "home", create=True)
    spec = _spec("http://remote.example/missing", b"missing")
    with _http_server({}) as ((host, port), recorded):
        DaemonProxy.for_home(home, environ={}).set(
            mode="custom", expected_revision=0, endpoint=f"http://{host}:{port}", no_proxy=[]
        )
        with pytest.raises(HcAcquisitionError, match="HTTP 404") as caught:
            download_hc_archive(spec, home / "missing", home=home, environ={})
        assert recorded == [("GET", spec.url)]
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert "missing-secret-banner" not in str(caught.value)


def test_managed_download_no_direct_fallback_and_redacted_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _http_server({"http://remote.example/bad-hash": b"tampered"}) as (
        (phost, pport),
        prec,
    ):
        _patch_dns(monkeypatch)
        home = secure_private_directory(tmp_path / "home", create=True)
        monkeypatch.setattr(manysys, "system_proxy_settings", lambda: {})
        DaemonProxy.for_home(home, environ={}).set(
            expected_revision=0,
            mode="custom",
            endpoint=f"http://{phost}:{pport}",
            no_proxy=[],
        )
        spec = _spec("https://remote.example:8443/hc.tar.gz", b"payload")
        with pytest.raises(HcAcquisitionError) as connect_err:
            download_hc_archive(
                spec,
                tmp_path / "a.bin",
                home=home,
                environ={},
                attempts=1,
                sleep=lambda _: None,
            )
        assert prec == [("CONNECT", "remote.example:8443")]
        assert (
            connect_err.value.category == "proxy_failed"
            and connect_err.value.__cause__ is None
        )
        assert all(
            s not in str(connect_err.value)
            for s in (phost, str(pport), "remote.example", "secret-proxy-banner")
        )

        bad_hash = HcTargetSpec(
            url="http://remote.example/bad-hash", sha256="0" * 64, size=8
        )
        with pytest.raises(HcAcquisitionError) as hash_err:
            download_hc_archive(
                bad_hash,
                tmp_path / "h.bin",
                home=home,
                environ={},
                attempts=1,
                sleep=lambda _: None,
            )
        assert (
            hash_err.value.category == "sha256_mismatch"
            and hash_err.value.__cause__ is None
        )

        bad_home = secure_private_directory(tmp_path / "bad-home", create=True)
        (bad_home / "daemon-proxy.json").write_text("{corrupt", encoding="utf-8")
        (bad_home / "daemon-proxy.json").chmod(0o600)
        with pytest.raises(HcAcquisitionError) as store_err:
            download_hc_archive(
                spec,
                tmp_path / "b.bin",
                home=bad_home,
                environ={},
                attempts=2,
                sleep=lambda _: (_ for _ in ()).throw(AssertionError("no retry")),
            )
        assert (
            store_err.value.category == "proxy_unavailable"
            and store_err.value.__cause__ is None
        )

        auto_home = secure_private_directory(tmp_path / "auto-home", create=True)
        with pytest.raises(HcAcquisitionError) as cred_err:
            download_hc_archive(
                spec,
                tmp_path / "c.bin",
                home=auto_home,
                environ={"HTTPS_PROXY": "http://alice:s3cret@proxy.example:8080"},
                attempts=2,
                sleep=lambda _: (_ for _ in ()).throw(AssertionError("no retry")),
            )
        assert (
            cred_err.value.category == "proxy_unavailable"
            and cred_err.value.__cause__ is None
        )
        assert all(
            s not in str(cred_err.value) for s in ("alice", "s3cret", "proxy.example")
        )

        with pytest.raises(HcAcquisitionError) as http_err:
            download_hc_archive(
                spec,
                tmp_path / "d.bin",
                opener=lambda *_a, **_kw: (_ for _ in ()).throw(
                    urllib.error.HTTPError(
                        "https://secret.example/hc", 407, "secret-auth-banner", {}, None
                    )
                ),
                attempts=1,
            )
        assert (
            http_err.value.category == "http_error" and http_err.value.__cause__ is None
        )
        assert "secret-auth-banner" not in str(
            http_err.value
        ) and "secret.example" not in str(http_err.value)


def test_supervisor_routes_default_acquisition_without_mutating_hc_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = host_hc_release_target()
    assert target is not None
    body = _archive(target, b"supervisor-hc")
    base = "/tmp" if Path("/tmp").is_dir() else None
    with (
        tempfile.TemporaryDirectory(prefix="hc", dir=base) as root,
        _http_server({"http://remote.example/hc.bin": body}) as ((phost, pport), prec),
    ):
        _patch_dns(monkeypatch)
        home = secure_private_directory(Path(root) / "h", create=True)
        monkeypatch.setattr(manysys, "system_proxy_settings", lambda: {})
        DaemonProxy.for_home(home, environ={}).set(
            expected_revision=0,
            mode="custom",
            endpoint=f"http://{phost}:{pport}",
            no_proxy=[],
        )
        supervisor = PrivateCoreSupervisor(
            home,
            lock=_lock("0.1.4", target, "http://remote.example/hc.bin", body),
            source_env={
                "HOME": root,
                "PATH": "/bin",
                "HTTPS_PROXY": "http://stale.example:9999",
                "MOBE_PROXY": "http://stale.example:9999",
            },
            launcher=lambda *_a: (_ for _ in ()).throw(
                AssertionError("hc must not launch")
            ),
        )
        try:
            assert supervisor.viewer_executable().read_bytes() == b"supervisor-hc"
            assert prec == [("GET", "http://remote.example/hc.bin")]
            assert all(key not in supervisor._environment for key in PROXY_ENV_KEYS)
        finally:
            supervisor.close_for_daemon_shutdown()


def test_proxy_route_notes_are_redacted_fixed_categories() -> None:
    for env, expected in (
        (
            {"ALL_PROXY": "http://alice:s3cret@proxy.example:8080"},
            "environment_all_proxy",
        ),
        ({"HTTPS_PROXY": "http://bob:tok3n@proxy.example:8443"}, "environment_proxy"),
        (
            {"ALL_PROXY": "socks5://carol:p4ss@socks.example:1080"},
            "unsupported_all_proxy",
        ),
        ({}, "platform_default"),
    ):
        _, note = proxy_opener(env)
        _, open_note = url_opener(env)
        assert note == expected and open_note == expected
        assert all(
            s not in note
            for s in (
                "alice",
                "s3cret",
                "bob",
                "tok3n",
                "carol",
                "p4ss",
                "proxy.example",
                "socks.example",
            )
        )


def test_helper_retries_keep_the_saved_route_until_the_next_download(tmp_path, monkeypatch):
    _patch_dns(monkeypatch)
    home = secure_private_directory(tmp_path / "home", create=True)
    settings = DaemonProxy.for_home(home, environ={})
    url = "http://remote.example/hc"
    target = _spec(url, b"payload")
    with (
        _http_server({url: b"invalid"}) as ((first_host, first_port), first),
        _http_server({url: b"payload"}) as ((next_host, next_port), second),
    ):
        settings.set(
            expected_revision=0, mode="custom",
            endpoint=f"http://{first_host}:{first_port}", no_proxy=[],
        )

        def change_route(_delay):
            settings.set(
                expected_revision=1, mode="custom",
                endpoint=f"http://{next_host}:{next_port}", no_proxy=[],
            )

        destination = home / "archive"
        with pytest.raises(HcAcquisitionError) as failed:
            download_hc_archive(target, destination, home=home, attempts=2, sleep=change_route)
        assert failed.value.category == "sha256_mismatch"
        assert not destination.exists()
        assert first == [("GET", url)] * 2 and second == []
        download_hc_archive(target, destination, home=home)
        assert destination.read_bytes() == b"payload"
        (home / "daemon-proxy.json").write_text("{corrupt", encoding="utf-8")
        with pytest.raises(HcAcquisitionError, match="proxy_unavailable"):
            download_hc_archive(target, home / "other", home=home)
        assert second == [("GET", url)]
