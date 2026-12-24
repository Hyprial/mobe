"""Choosing a package source against loopback servers only."""

import base64
import hashlib
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from mobe.kernel import file_modes_are_significant
from mobe.kernel.impl import package_source as subject
from mobe.kernel.impl.package_source import catalog, probe

BODY = bytes(range(256)) * 256
SAMPLE = catalog.PackageSample("tiny", "packages/tiny.whl", len(BODY), hashlib.sha256(BODY).hexdigest())
INDEX = '<a href="../../packages/tiny.whl#sha256=0">tiny.whl</a>'


@dataclass
class Behaviour:
    index: str = INDEX
    body: bytes = BODY
    status: int = 200
    redirect: str = ""
    cut: bool = False
    first_byte_delay: float = 0.0
    chunk_delay: float = 0.0
    seen: list = field(default_factory=list)
    headers: list = field(default_factory=list)
    over: threading.Event = field(default_factory=threading.Event)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        plan = self.server.behaviour
        plan.seen.append(self.path)
        plan.headers.append(dict(self.headers))
        plan.over.wait(plan.first_byte_delay)
        if plan.redirect:
            self.send_response(302)
            self.send_header("Location", plan.redirect + self.path)
            self.end_headers()
            return
        body = plan.index.encode() if "/simple/" in self.path else plan.body
        self.send_response(plan.status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            for start in range(0, len(body) // 2 if plan.cut else len(body), 8192):
                self.wfile.write(body[start:start + 8192])
                self.wfile.flush()
                if "/simple/" not in self.path:
                    plan.over.wait(plan.chunk_delay)
        except OSError:
            pass


@contextmanager
def serving(**behaviour):
    """One source; leaving it ends its connections and the downloads that lost, on both sides."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = False
    server.behaviour = Behaviour(**behaviour)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        yield subject.PackageSource(base, f"{base}/simple", base), server.behaviour
    finally:
        server.behaviour.over.set()
        server.shutdown()
        server.server_close()
        for thread in threading.enumerate():
            if thread.name == "mobe-package-source":
                thread.join(10)
                assert not thread.is_alive()


@pytest.fixture(autouse=True)
def plain_environment(monkeypatch, tmp_path):
    for name in ("http", "https", "all", "no"):
        monkeypatch.delenv(f"{name}_proxy", raising=False)
        monkeypatch.delenv(f"{name}_proxy".upper(), raising=False)
    monkeypatch.delenv(catalog.NETWORK_ISOLATED_NAME, raising=False)
    monkeypatch.setattr(probe, "system_proxy_settings", dict)
    real = catalog._uv_config_files
    monkeypatch.setattr(
        catalog,
        "_uv_config_files",
        lambda environ: tuple(p for p in real(environ) if p.is_relative_to(tmp_path)),
    )
    folders = catalog._project_folders
    monkeypatch.setattr(
        catalog,
        "_project_folders",
        lambda directory: tuple(p for p in folders(directory) if p.is_relative_to(tmp_path)),
    )


@pytest.fixture
def environ(tmp_path):
    return {"HOME": str(tmp_path)}


def measure(environ, official, *mirrors, head_start=0.3, limit=1.5):
    return probe.measure(
        environ, official=official, mirrors=mirrors, sample=SAMPLE, head_start=head_start, limit=limit
    )


def test_a_fast_official_source_wins_and_no_mirror_is_contacted(environ):
    with serving() as (official, _), serving() as (mirror, seen):
        assert measure(environ, official, mirror, head_start=5, limit=6).source == official
        assert seen.seen == []


def test_low_latency_does_not_hide_a_slow_official_source(environ):
    with serving(chunk_delay=1) as (official, seen), serving() as (mirror, _):
        found = measure(environ, official, mirror, limit=5)
        assert found.source == mirror
        assert found.seconds >= 0.3
        assert len(seen.seen) == 2


def test_an_unreachable_official_source_does_not_cost_the_head_start(environ):
    gone = subject.PackageSource("gone", "http://127.0.0.1:9/simple", "http://127.0.0.1:9")
    with serving() as (mirror, _):
        found = measure(environ, gone, mirror, head_start=30, limit=40)
        assert found.source == mirror
        assert found.seconds < 20


@pytest.mark.parametrize("behaviour", [{"status": 404}, {"status": 410}, {"body": b"other"}, {"index": "sign in"}])
def test_an_expired_sample_keeps_the_official_source_quietly(environ, behaviour):
    with serving(**behaviour) as (official, _), serving() as (mirror, seen):
        found = measure(environ, official, mirror, head_start=5, limit=6)
        assert (found.source, found.reason) == (None, "the sample has expired")
        assert seen.seen == []


@pytest.mark.parametrize(
    "behaviour",
    [
        {"status": 404},
        {"body": BODY[:-1] + b"x"},
        {"index": '<a href="http://127.0.0.2/tiny.whl">tiny.whl</a>'},
        {"index": '{"files": [{"url": "https://files.example/tiny.whl"}]}'},
        {"redirect": "http://127.0.0.2:9"},
    ],
)
def test_a_wrong_mirror_is_left_out_and_another_one_is_used(environ, behaviour):
    with serving(chunk_delay=1) as (official, _), serving(**behaviour) as (wrong, seen):
        assert measure(environ, official, wrong).source is None
        assert seen.seen
        with serving(first_byte_delay=0.1) as (good, _):
            assert measure(environ, official, wrong, good, limit=5).source == good


def test_a_mirror_that_redirects_to_a_working_host_is_left_out(environ):
    """The other host would deliver the right bytes, so only the redirect rule refuses it."""

    with serving(chunk_delay=1) as (official, _), serving() as (target, reached):
        with serving(redirect=target.files_url) as (mirror, seen):
            assert measure(environ, official, mirror).source is None
            assert seen.seen
            assert reached.seen == []


def test_a_download_that_lost_ends_soon_although_its_server_stays_silent(environ):
    with serving(first_byte_delay=30) as (official, _), serving() as (mirror, _):
        assert measure(environ, official, mirror, head_start=0.1, limit=1.0).source == mirror
        ends = time.monotonic() + 3
        while any(item.name == "mobe-package-source" for item in threading.enumerate()):
            assert time.monotonic() < ends
            time.sleep(0.02)


def test_the_time_limit_holds_when_nothing_delivers(environ):
    with serving(first_byte_delay=3) as (official, _), serving(first_byte_delay=3) as (mirror, _):
        found = measure(environ, official, mirror, limit=0.6)
        assert found.source is None
        assert 0.6 <= found.seconds < 1.5


@pytest.mark.parametrize("name", catalog.USER_INDEX_NAMES)
def test_an_index_in_the_environment_is_left_alone(environ, name):
    with serving() as (official, first), serving() as (mirror, second):
        choice = subject.choose_package_source(
            {**environ, name: "anything"}, official=official, mirrors=(mirror,), sample=SAMPLE
        )
        assert (choice.chosen, choice.index_url) == (False, None)
        assert subject.next_package_source(environ, choice, mirrors=(mirror,), sample=SAMPLE) is None
        assert first.seen == second.seen == []


SYSTEM_CONFIG = "XDG_CONFIG_DIRS" if file_modes_are_significant() else "PROGRAMDATA"


@pytest.mark.parametrize("variable", [None, "XDG_CONFIG_HOME", "APPDATA", SYSTEM_CONFIG])
def test_a_uv_configuration_file_is_left_alone(environ, tmp_path, variable):
    root = tmp_path / ".config" if variable is None else tmp_path / "elsewhere"
    child = environ if variable is None else {**environ, variable: str(root)}
    assert catalog.why_not_to_choose(child) is None
    (root / "uv").mkdir(parents=True)
    (root / "uv" / "uv.toml").write_text("not even toml [", encoding="utf-8")
    assert catalog.why_not_to_choose(child) == "set by the user"


@pytest.mark.parametrize(
    ("name", "text", "kept"),
    [
        ("uv.toml", "", True),
        ("pyproject.toml", "[tool.uv]\noffline = false\n", True),
        ("pyproject.toml", "[[tool.uv.index]]\nurl = 'https://example.invalid'\n", True),
        ("pyproject.toml", "not even toml [", True),
        ("pyproject.toml", "[project]\nname = 'x'\n", False),
        ("pyproject.toml", "tool = 1\n", False),
    ],
)
@pytest.mark.parametrize("below", [".", "a/b"])
def test_the_settings_of_the_project_uv_runs_in_are_left_alone(environ, tmp_path, name, text, kept, below):
    directory = tmp_path / "project" / below
    directory.mkdir(parents=True)
    assert subject.why_not_to_choose(environ, directory) is None
    (tmp_path / "project" / name).write_text(text, encoding="utf-8")
    assert subject.why_not_to_choose(environ, directory) == ("set by the user" if kept else None)
    assert subject.why_not_to_choose(environ) is None
    assert subject.why_not_to_choose({**environ, "UV_NO_CONFIG": "1"}, directory) is None


def test_isolation_of_either_environment_stops_the_measurement(environ, monkeypatch):
    assert catalog.why_not_to_choose({**environ, catalog.NETWORK_ISOLATED_NAME: ""}) == "network isolated"
    monkeypatch.setenv(catalog.NETWORK_ISOLATED_NAME, "1")
    assert catalog.why_not_to_choose(environ) == "network isolated"


def test_the_choice_names_the_index_only_for_a_mirror(environ):
    with serving() as (official, _), serving() as (mirror, _):
        first = subject.choose_package_source(environ, official=official, mirrors=(mirror,), sample=SAMPLE)
        assert (first.chosen, first.source, first.index_url) == (True, subject.OFFICIAL_SOURCE, None)
    with serving(status=503) as (official, _), serving() as (mirror, _):
        first = subject.choose_package_source(environ, official=official, mirrors=(mirror,), sample=SAMPLE)
        assert (first.chosen, first.index_url) == (True, mirror.index_url)


def test_a_failed_mirror_is_followed_by_the_official_source(environ):
    with serving() as (mirror, seen):
        failed = subject.PackageSourceChoice(mirror, "finished first")
        following = subject.next_package_source(environ, failed, mirrors=(mirror,), sample=SAMPLE)
        assert following.source == subject.OFFICIAL_SOURCE
        assert seen.seen == []


def test_a_failed_official_source_is_followed_by_a_usable_mirror(environ):
    failed = subject.PackageSourceChoice(subject.OFFICIAL_SOURCE, "fast enough")
    with serving() as (mirror, _):
        following = subject.next_package_source(environ, failed, mirrors=(mirror,), sample=SAMPLE)
        assert following.index_url == mirror.index_url
    with serving(status=404) as (mirror, _):
        assert subject.next_package_source(environ, failed, mirrors=(mirror,), sample=SAMPLE) is None


@pytest.mark.parametrize("name", ["http_proxy", "HTTP_PROXY", "ALL_PROXY"])
def test_the_measurement_uses_the_proxy_of_the_child(environ, name):
    remote = subject.PackageSource("remote", "http://source.invalid/simple", "http://source.invalid")
    with serving() as (proxy, seen):
        address = proxy.files_url.replace("http://", "http://user:p%40ss@")
        assert measure({**environ, name: address}, remote, limit=5).source == remote
        assert seen.seen == ["http://source.invalid/simple/tiny/", "http://source.invalid/packages/tiny.whl"]
        token = base64.b64encode(b"user:p@ss").decode()
        assert all(item["Proxy-Authorization"] == f"Basic {token}" for item in seen.headers)


def test_the_proxy_of_this_process_is_not_used(environ, monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    with serving() as (official, _):
        assert measure(environ, official, limit=5).source == official


def test_the_system_proxy_is_used_only_when_no_environment_names_one(environ, monkeypatch):
    remote = subject.PackageSource("remote", "http://source.invalid/simple", "http://source.invalid")
    with serving() as (proxy, seen):
        monkeypatch.setattr(probe, "system_proxy_settings", lambda: {"http": proxy.files_url})
        assert measure(environ, remote, limit=5).source == remote
        assert len(seen.seen) == 2


def test_a_proxy_script_means_a_direct_route(environ, monkeypatch):
    def unsupported():
        raise ValueError("automatic proxy configuration")

    monkeypatch.setattr(probe, "system_proxy_settings", unsupported)
    with serving() as (official, _):
        assert measure(environ, official, limit=5).source == official


def test_no_proxy_of_the_child_is_honoured(environ):
    child = {**environ, "http_proxy": "http://127.0.0.1:9", "no_proxy": "127.0.0.1"}
    with serving() as (official, _):
        assert measure(child, official, limit=5).source == official


def test_a_proxy_that_cannot_be_measured_never_falls_back_to_a_direct_route(environ):
    with serving() as (official, first), serving() as (mirror, second):
        child = {**environ, "ALL_PROXY": "socks5://127.0.0.1:9"}
        assert measure(child, official, mirror, limit=5).source is None
        assert first.seen == second.seen == []


def test_every_listed_source_uses_https_and_one_host_for_a_mirror():
    for source in (subject.OFFICIAL_SOURCE, *subject.MIRROR_SOURCES):
        assert source.index_url.startswith("https://") and source.files_url.startswith("https://")
    for source in subject.MIRROR_SOURCES:
        assert source.files_on_index_host
        assert probe._origin(source.index_url) == probe._origin(source.files_url)


@pytest.mark.parametrize(
    "behaviour", [{"cut": True}, {"status": 401}, {"status": 403}, {"redirect": "http://127.0.0.2:9"}]
)
def test_a_blocked_or_broken_official_source_is_not_an_expired_sample(environ, behaviour):
    with serving(**behaviour) as (official, _), serving() as (mirror, _):
        assert measure(environ, official, mirror, head_start=5, limit=6).source == mirror


def test_a_system_proxy_that_cannot_be_used_stops_the_measurement(environ, monkeypatch):
    def unsupported():
        raise ValueError("system proxy settings use an unsupported configuration")

    monkeypatch.setattr(probe, "system_proxy_settings", unsupported)
    with serving() as (official, seen), serving() as (mirror, also):
        assert measure(environ, official, mirror).source is None
        assert seen.seen == also.seen == []


@pytest.mark.parametrize("page", [
    '{"files": [{"url": "http:\\/\\/127.0.0.2:9\\/x.whl"}]}',
    "<A HREF=http://127.0.0.2:9/x.whl>x</A>",
])
def test_files_on_another_host_are_found_in_every_form_of_an_index(environ, page):
    with serving(status=500) as (official, _), serving(index=page) as (mirror, _):
        assert measure(environ, official, mirror).source is None


def test_a_json_index_with_escaped_slashes_is_accepted(environ):
    page = '{"files": [{"url": "..\\/..\\/packages\\/tiny.whl"}]}'
    with serving(status=500) as (official, _), serving(index=page) as (mirror, _):
        assert measure(environ, official, mirror).source == mirror


@pytest.mark.parametrize(("value", "kept"), [("0", True), ("false", True), ("1", False), ("true", False)])
def test_uv_no_config_counts_only_when_it_is_on(environ, tmp_path, value, kept):
    (tmp_path / ".config" / "uv").mkdir(parents=True)
    (tmp_path / ".config" / "uv" / "uv.toml").touch()
    assert (subject.why_not_to_choose({**environ, "UV_NO_CONFIG": value}) is not None) is kept


def test_a_user_with_an_own_index_gets_no_next_source(environ):
    failed = subject.PackageSourceChoice(subject.OFFICIAL_SOURCE, "failed")
    with serving() as (mirror, seen):
        found = subject.next_package_source(
            {**environ, "UV_INDEX_URL": "https://example.invalid"}, failed, mirrors=(mirror,), sample=SAMPLE
        )
        assert (found, seen.seen) == (None, [])
