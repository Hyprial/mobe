"""Transport diagnostics and budgets use fake openers, never live credentials."""
from http.client import HTTPException
from pathlib import Path
import ssl
from types import SimpleNamespace
from urllib.error import URLError
from urllib.request import Request

import pytest

ROOT = Path(__file__).resolve().parents[4]
SIGNED_URL = "https://sentinel-user:sentinel-password@example.invalid/bucket/wheel.whl?X-Amz-Signature=sentinel-signature"


@pytest.fixture
def transport(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts/ci"))
    import r2_upload
    return r2_upload


@pytest.mark.parametrize("error,diagnostic", [
    (TimeoutError(SIGNED_URL), "TimeoutError"),
    (ConnectionResetError(54, SIGNED_URL), "ConnectionResetError errno 54"),
    (ssl.SSLError(1, SIGNED_URL), "SSLError errno 1"),
    (URLError(TimeoutError(SIGNED_URL)), "URLError reason TimeoutError"),
    (URLError(ConnectionResetError(54, SIGNED_URL)),
     "URLError reason ConnectionResetError errno 54"),
    (URLError(ssl.SSLError(1, SIGNED_URL)), "URLError reason SSLError errno 1"),
    (URLError(SIGNED_URL), "URLError reason str"),
    (HTTPException(SIGNED_URL), "HTTPException"),
])


def test_network_failure_is_diagnostic_and_secret_free(transport, monkeypatch, error, diagnostic):
    attempts, sleeps, checks = [], [], []

    def fail(request, *, timeout):
        attempts.append(timeout)
        raise error

    monkeypatch.setattr(transport, "build_opener", lambda *_: SimpleNamespace(open=fail))
    monkeypatch.setattr(transport.time, "sleep", sleeps.append)
    with pytest.raises(RuntimeError) as caught:
        transport.transfer(Request(SIGNED_URL, data=b"wheel", method="PUT"),
                           before_attempt=lambda: checks.append(True))
    message = str(caught.value)
    assert message == f"network error ({diagnostic}): PUT wheel.whl"
    for secret in (SIGNED_URL, "sentinel-user", "sentinel-password", "sentinel-signature",
                   "X-Amz", "example.invalid"):
        assert secret not in message
    assert caught.value.__context__ is None
    assert len(attempts) == len(checks) == 3
    assert sleeps == [10, 60]


@pytest.mark.parametrize("method,size,timeout", [
    ("GET", 0, 15), ("PUT", 0, 15), ("PUT", 128 * 1024, 16),
    ("PUT", 20 * 1024 * 1024, 175),
])


def test_opener_receives_size_budget(transport, monkeypatch, method, size, timeout):
    timeouts = []

    def fail(request, *, timeout):
        timeouts.append(timeout)
        raise TimeoutError("synthetic")

    monkeypatch.setattr(transport, "build_opener", lambda *_: SimpleNamespace(open=fail))
    monkeypatch.setattr(transport.time, "sleep", lambda _: None)
    request = Request("https://example.invalid/wheel.whl",
                      data=b"x" * size if method == "PUT" else None, method=method)
    with pytest.raises(RuntimeError):
        transport.transfer(request)
    assert timeouts == [timeout] * 3


def test_timeout_math_is_capped_without_allocating_large_bodies(transport):
    assert transport.transfer_timeout("PUT", 1024**3) == 300
    assert transport.transfer_timeout("PUT", 100 * 1024**3) == 300
    assert transport.transfer_timeout("GET", 1024**3) == 15


def test_anonymous_read_back_names_its_user_agent(transport, monkeypatch):
    # dl.hyprial.com's Cloudflare zone answers urllib's default
    # "Python-urllib/x.y" with 403 (error 1010); the read-back must send its own UA.
    seen = []
    monkeypatch.setattr(transport, "transfer", lambda request, **_: seen.append(request))
    obj = SimpleNamespace(key="wheel/internal/mobe-0.5.5.1-py3-none-any.whl", body=b"wheel")
    transport.verify_public(obj)
    user_agent = seen[0].get_header("User-agent")
    assert user_agent and not user_agent.startswith("Python-urllib")


IMMUTABLE = "public, max-age=31536000, immutable"
SHORT = "max-age=60, must-revalidate"


@pytest.mark.parametrize(("key", "expected"), [
    ("wheel/internal/mobe-0.5.6.3+g0da9af5-py3-none-any.whl", IMMUTABLE),
    ("desktop/v0.5.6/mobe-0.5.6.dmg", IMMUTABLE),
    ("desktop/nightly/0.5.6+g0da9af5/mobe.apk", IMMUTABLE),
    ("release/internal/0.5.6.3+g0da9af5/release-manifest.json", IMMUTABLE),
    ("wheel/internal/SHA256SUMS", SHORT),
    ("wheel/internal/SHA256SUMS.v2", SHORT),
    ("wheel/stable/SHA256SUMS.v2", SHORT),
    ("wheel/v0.5.6/SHA256SUMS", SHORT),
    ("desktop/v0.5.6/SHA256SUMS", SHORT),
    ("desktop/nightly/0.5.6+g0da9af5/SHA256SUMS", SHORT),
    ("release/internal.json", SHORT),
    ("release/nightly.json", SHORT),
    ("release/stable.json", SHORT),
    ("release/changelog.json", SHORT),
    ("install.sh", SHORT),
    ("install.ps1.sha256", SHORT),
    ("something/new.bin", SHORT),
])
def test_only_versioned_files_are_cached_for_good(transport, key, expected):
    assert transport.cache_control(key) == expected


def test_an_upload_stores_the_cache_and_type_the_domain_will_serve(transport, s3):
    client = transport.R2({"R2_ACCESS_KEY_ID": "a", "R2_SECRET_ACCESS_KEY": "b", "R2_BUCKET": "test-bucket",
                           "R2_ENDPOINT": "https://" + "a" * 32 + ".r2.cloudflarestorage.com"}, endpoint=s3.url)
    wheel, sums = "wheel/internal/mobe-1+g0da9af5-py3-none-any.whl", "wheel/internal/SHA256SUMS"
    sums_v2 = "wheel/internal/SHA256SUMS.v2"
    client.put(transport.Object(wheel, b"x", "application/zip"))
    client.put(transport.Object(sums_v2, b"y", "text/plain; charset=utf-8"))
    client.put(transport.Object(sums, b"y", "text/plain; charset=utf-8"))
    assert s3.metadata == {
        wheel: (IMMUTABLE, "application/zip"),
        sums_v2: (SHORT, "text/plain; charset=utf-8"),
        sums: (SHORT, "text/plain; charset=utf-8"),
    }


def _serve_manifest(routes: dict[str, tuple[int, bytes]]):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            status, body = routes.get(self.path, (404, b""))
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{server.server_port}", seen


def test_public_wheel_manifest_reads_v2_and_falls_back_only_on_404(transport, monkeypatch):
    from urllib.error import HTTPError

    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")

    server, thread, base, seen = _serve_manifest({
        "/wheel/internal/SHA256SUMS.v2": (200, b"v2-bytes\n"),
        "/wheel/internal/SHA256SUMS": (200, b"v1-bytes\n"),
        "/wheel/nightly/SHA256SUMS": (200, b"legacy-nightly\n"),
        "/wheel/stable/SHA256SUMS.v2": (500, b"boom"),
        "/wheel/stable/SHA256SUMS": (200, b"stable-legacy\n"),
        "/wheel/denied/SHA256SUMS.v2": (403, b"forbidden"),
        "/wheel/denied/SHA256SUMS": (200, b"denied-legacy\n"),
        "/wheel/malformed/SHA256SUMS.v2": (200, b"not a valid manifest\n"),
        "/wheel/malformed/SHA256SUMS": (200, b"valid-legacy\n"),
    })
    try:
        assert transport.public_wheel_manifest("internal", public_base=base) == b"v2-bytes\n"
        assert seen == ["/wheel/internal/SHA256SUMS.v2"]

        seen.clear()
        assert transport.public_wheel_manifest("nightly", public_base=base) == b"legacy-nightly\n"
        assert seen == ["/wheel/nightly/SHA256SUMS.v2", "/wheel/nightly/SHA256SUMS"]

        seen.clear()
        with pytest.raises(FileNotFoundError):
            transport.public_wheel_manifest("nightly", public_base=base, allow_fallback=False)
        assert seen == ["/wheel/nightly/SHA256SUMS.v2"]

        seen.clear()
        with pytest.raises(FileNotFoundError):
            transport.public_wheel_manifest("absent", public_base=base)
        assert seen == ["/wheel/absent/SHA256SUMS.v2", "/wheel/absent/SHA256SUMS"]

        for track, code in (("stable", 500), ("denied", 403)):
            seen.clear()
            with pytest.raises(HTTPError) as exc:
                transport.public_wheel_manifest(track, public_base=base)
            assert exc.value.code == code
            assert seen == [f"/wheel/{track}/SHA256SUMS.v2"]

        seen.clear()
        assert transport.public_wheel_manifest("malformed", public_base=base) == b"not a valid manifest\n"
        assert seen == ["/wheel/malformed/SHA256SUMS.v2"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_public_wheel_manifest_refuses_silent_fallback_to_frozen_legacy_list(transport, monkeypatch):
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")

    digest = "a" * 64
    platforms = (
        "macosx_13_0_arm64",
        "macosx_13_0_x86_64",
        "manylinux_2_17_x86_64.manylinux2014_x86_64",
        "manylinux_2_17_aarch64.manylinux2014_aarch64",
        "win_amd64",
    )
    equal_legacy = "".join(f"{digest}  mobe-0.5.6.2-cp312-abi3-{p}.whl\n" for p in platforms).encode("ascii")
    frozen_legacy = "".join(
        f"{digest}  mobe-{'0.5.5.7' if p == 'win_amd64' else '0.5.6.3'}-cp312-abi3-{p}.whl\n"
        for p in platforms
    ).encode("ascii")

    server, thread, base, seen = _serve_manifest({
        "/wheel/unfrozen/SHA256SUMS": (200, equal_legacy),
        "/wheel/frozen/SHA256SUMS": (200, frozen_legacy),
    })
    try:
        assert transport.public_wheel_manifest("unfrozen", public_base=base) == equal_legacy
        assert seen == ["/wheel/unfrozen/SHA256SUMS.v2", "/wheel/unfrozen/SHA256SUMS"]

        seen.clear()
        with pytest.raises(ValueError, match="SHA256SUMS.v2.*missing|frozen"):
            transport.public_wheel_manifest("frozen", public_base=base)
        assert seen == ["/wheel/frozen/SHA256SUMS.v2", "/wheel/frozen/SHA256SUMS"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
