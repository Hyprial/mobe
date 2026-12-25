import errno
import os
import socket
import ssl
import time
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from mobe.core.app.application import DaemonApplication
from mobe.core.app.composition import build_device_tools
from mobe.core.app.configuration.daemon_proxy import DaemonProxy
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.edge.adapters.provider.magpie import device_tools as tools
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.core.runtime.ports import ModelProviderError
from mobe.kernel import DaemonRequestError, ipc_errors, posix_metadata_enforced
from mobe.kernel.impl.manysys.fs import account
from tests.support.runtime.environment import UNIT_USER_ID

real_download = tools.download
unix_only = pytest.mark.skipif(not posix_metadata_enforced(), reason="needs Unix users and groups")
if posix_metadata_enforced():
    import grp
    import pwd


def test_exact_operator_tool_surface_and_retry_policy():
    policies = {
        "user.provider.tools.inspect": (False, "safe"),
        "user.provider.tools.install": (True, "never"),
        "user.provider.tools.operation": (False, "safe"),
        "user.provider.tools.cancel": (True, "never"),
    }
    registered = {
        spec.name: spec for spec in METHOD_REGISTRY.specs
        if spec.name.startswith("user.provider.tools.")
    }
    assert registered.keys() == policies.keys()
    for name, spec in registered.items():
        assert spec.http_exposed and spec.http_binding is not None
        assert spec.audience == ("local-operator",)
        assert (spec.mutates, spec.retry) == policies[name]


def test_operator_only_and_fixed_arguments(monkeypatch):
    name = "user.provider.tools.inspect"
    monkeypatch.setattr(tools, "resolve", lambda _: None)
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(SimpleNamespace(), name, {"tool": "pi"}, trusted_message_origin="agent")
    assert refused.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    with pytest.raises(DaemonRequestError):
        METHOD_REGISTRY.invoke(SimpleNamespace(), name, {"tool": "other"}, trusted_message_origin="ipc")
    with pytest.raises(DaemonRequestError):
        METHOD_REGISTRY.invoke(SimpleNamespace(), "user.provider.tools.install",
                               {"tool": "magpie", "approve": False}, trusted_message_origin="ipc")
    app = SimpleNamespace(device_tools=build_device_tools(Event()))
    assert METHOD_REGISTRY.invoke(app, name, {"tool": "pi"},
                                  trusted_message_origin="ipc")["state"] == "missing"


def test_read_only_probe_reports_the_version_and_the_service(monkeypatch):
    monkeypatch.setattr(tools, "resolve", lambda tool: "/bin/" + tool)
    outputs = iter(["magpie 0.1.5692", "the magpie service is not running", "99.0.0", "secret raw text"])
    monkeypatch.setattr(tools, "read", lambda *args: next(outputs))
    gateway = tools.inspect("magpie")
    assert gateway["version"] == "0.1.5692" and gateway["service"] == "stopped"
    assert tools.inspect("pi")["compatibility"] == "unsupported"
    result = tools.inspect("codex")
    assert result["state"] == "failed" and "secret" not in str(result)


@pytest.mark.parametrize("version", ["0.1.1", "0.1.5692", "0.1.7042", "99.0.0", "2.0.0-beta.1", "dev"])
def test_every_magpie_version_is_reported_without_a_judgement(monkeypatch, version):
    monkeypatch.setattr(tools, "resolve", lambda tool: "/bin/" + tool)
    outputs = iter(["magpie " + version, "the magpie service is running"])
    monkeypatch.setattr(tools, "read", lambda *args: next(outputs))
    row = tools.inspect("magpie")
    assert (row["state"], row["version"], row["compatibility"], row["service"]) == (
        "installed", version, "unknown", "running",
    )


@pytest.mark.parametrize(("output", "state", "version"), [
    ("2.0.0-beta.1", "installed", "2.0.0-beta.1"),
    ("", "failed", ""),
    ("version unavailable", "failed", ""),
])
def test_bare_magpie_version_is_found_but_non_version_output_is_not(monkeypatch, output, state, version):
    monkeypatch.setattr(tools, "resolve", lambda _: "/bin/magpie")
    outputs = iter([output, "the magpie service is running"])
    monkeypatch.setattr(tools, "read", lambda *args: next(outputs))
    row = tools.inspect("magpie")
    assert (row["state"], row["version"], row["compatibility"], row["service"]) == (
        state, version, "unknown", "running",
    )


@pytest.mark.parametrize(("version", "expected"), [
    ("0.85.1", "supported"), ("1.2.0", "supported"), ("1.3.0", "supported"), ("1.11.0", "supported"),
    ("1.12.0", "unsupported"),
])
def test_pi_keeps_its_own_version_list(version, expected):
    assert tools.compatibility("pi", version) == expected


@pytest.fixture
def install(tmp_path, monkeypatch):
    target = tmp_path / "magpie"
    monkeypatch.setattr(tools, "destination", lambda: target)
    monkeypatch.setattr(tools, "resolve", lambda _: None)
    monkeypatch.setattr(tools, "release", lambda: ("linux-amd64", 4, sha256(b"test").hexdigest()))
    monkeypatch.setattr(tools, "download", lambda *_: BytesIO(b"test"))
    return target


def test_atomic_verified_install_and_no_overwrite(install):
    job = tools.Install(Event())
    job.run()
    assert job.snapshot()["phase"] == "installed" and install.read_bytes() == b"test"
    assert job.snapshot()["received"] == 4
    install.write_bytes(b"existing")
    retry = tools.Install(Event())
    retry.run()
    assert retry.snapshot()["phase"] == "failed" and install.read_bytes() == b"existing"


@pytest.mark.parametrize(("err", "reason"), [
    (errno.ENOSPC, "space"), (errno.EIO, "disk"),
    (errno.EACCES, "destination"), (errno.EEXIST, "destination"),
])
def test_publish_failure_classifies_link_errno_after_verification(install, monkeypatch, err, reason):
    job = tools.Install(Event())
    attempted = []

    def refuse_link(source, target):
        attempted.append((Path(source).read_bytes(), target, job.snapshot()["phase"]))
        raise OSError(err, "synthetic link failure")

    monkeypatch.setattr(tools.os, "link", refuse_link)
    job.run()
    assert attempted == [(b"test", install, "publishing")]
    receipt = job.snapshot()
    assert (receipt["phase"], receipt["reason"]) == ("failed", reason)
    assert not list(install.parent.iterdir())


@pytest.mark.parametrize("data", [b"bad!", b"x", b"overflow"])
def test_bad_digest_or_size_never_published(install, monkeypatch, data):
    monkeypatch.setattr(tools, "download", lambda *_: BytesIO(data))
    job = tools.Install(Event())
    job.run()
    assert job.snapshot()["phase"] == "failed" and not list(install.parent.iterdir())


def test_cancel_cleans_staging_and_allows_retry(install, monkeypatch):
    job = tools.Install(Event())

    def stream(*_):
        job.cancel()
        return BytesIO(b"test")

    monkeypatch.setattr(tools, "download", stream)
    job.run()
    assert job.snapshot()["phase"] == "canceled" and not list(install.parent.iterdir())
    monkeypatch.setattr(tools, "download", lambda *_: BytesIO(b"test"))
    retry = tools.Install(Event())
    retry.run()
    assert retry.snapshot()["phase"] == "installed"


def test_redirect_rejects_untrusted_destination():
    for url in ("http://release-assets.githubusercontent.com/file", "https://example.invalid/x"):
        with pytest.raises(ValueError):
            tools.ReleaseRedirect().redirect_request(None, None, 302, "", {}, url)


def test_adapter_refuses_to_start_without_explicit_magpie_approval(monkeypatch):
    manager = build_device_tools(Event())
    monkeypatch.setattr(tools, "download", lambda *_: pytest.fail("unexpected download"))
    for tool, approve in (("magpie", False), ("magpie", 1), ("pi", True)):
        with pytest.raises(ModelProviderError, match="tool_approval_required"):
            manager.start_tool_download(tool=tool, approve=approve)


MACHINES = {
    "linux-amd64": ("Linux", "x86_64"), "linux-arm64": ("Linux", "aarch64"),
    "darwin-amd64": ("Darwin", "x86_64"), "darwin-arm64": ("Darwin", "arm64"),
}
APPROVED = {
    ("0.1.7042", "linux-amd64", "28a9669f5f30f810537a4ed44d955d4249f63a786fba15d2af8b7a7668147cb5"),
    ("0.1.7042", "linux-arm64", "5db26eccb4425484d88f9f909147e8493383f4bce11055919d8705733e8ed411"),
    ("0.1.7042", "darwin-amd64", "edc04d793ba001e7559e1a18e44f8f3bdb22e9f795a2b17bc23cdd043d1afd8e"),
    ("0.1.7042", "darwin-arm64", "521b52a921af043535179706e18e7948761d855a56e2d2bed8c2491a2bc41fbd"),
}


def on_machine(monkeypatch, system, arch):
    monkeypatch.setattr(tools, "platform", SimpleNamespace(system=lambda: system, machine=lambda: arch))


@pytest.mark.parametrize("asset", sorted(MACHINES))
def test_approval_opens_only_the_exact_pinned_release(asset, monkeypatch):
    on_machine(monkeypatch, *MACHINES[asset])
    assert tools.APPROVED_DOWNLOADS == APPROVED
    size, digest = tools.RELEASES[asset]
    assert tools.release() == (asset, size, digest)
    with monkeypatch.context() as absent:
        absent.setattr(tools, "resolve", lambda _: None)
        absent.setattr(tools, "destination", lambda: Path("magpie"))
        assert tools.inspect("magpie")["automatic"] is True
    for version, pinned in (("0.1.9999", digest), ("0.1.7042", "0" * 64), ("0.1.9999", "0" * 64)):
        with monkeypatch.context() as changed:
            changed.setattr(tools, "VERSION", version)
            changed.setitem(tools.RELEASES, asset, (size, pinned))
            assert tools.release() is None


@pytest.mark.parametrize("system, arch", [("Windows", "AMD64"), ("Linux", "riscv64")])
def test_other_platforms_keep_the_manual_guide(system, arch, monkeypatch):
    on_machine(monkeypatch, system, arch)
    assert tools.release() is None


@pytest.mark.parametrize("asset", sorted(MACHINES))
def test_new_version_is_manual_only_even_with_operator_approval(asset, tmp_path, monkeypatch):
    on_machine(monkeypatch, *MACHINES[asset])
    monkeypatch.setattr(tools, "VERSION", "0.1.9999")
    monkeypatch.setattr(tools, "resolve", lambda _: None)
    monkeypatch.setattr(tools, "destination", lambda: tmp_path / "magpie")
    monkeypatch.setattr(tools, "download", lambda *_: pytest.fail("download must not start"))
    app = SimpleNamespace(device_tools=build_device_tools(Event()))
    result = METHOD_REGISTRY.invoke(
        app, "user.provider.tools.inspect", {"tool": "magpie"}, trusted_message_origin="ipc",
    )
    assert result["state"] == "missing" and result["automatic"] is False
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(
            app, "user.provider.tools.install", {"tool": "magpie", "approve": True},
            trusted_message_origin="ipc",
        )
    assert refused.value.code == ipc_errors.SERVICE_UNAVAILABLE
    assert not list(tmp_path.iterdir())


def test_download_goes_through_the_saved_daemon_proxy(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    seen = []
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(10)

        def refuse():
            connection, _ = server.accept()
            with connection:
                seen.append(connection.recv(4096))
                connection.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")

        proxy = DaemonProxy.for_home(home)
        proxy.set(expected_revision=proxy.read_settings()["revision"], mode="custom",
                  endpoint=f"http://127.0.0.1:{server.getsockname()[1]}", no_proxy=[])
        def loopback_only(host, port, *args, **kwargs):
            if host != "127.0.0.1":
                raise OSError("no name resolution in this test")
            return real_lookup(host, port, *args, **kwargs)

        real_lookup = socket.getaddrinfo
        monkeypatch.setattr(socket, "getaddrinfo", loopback_only)
        on_machine(monkeypatch, "Linux", "x86_64")
        monkeypatch.setattr(tools, "destination", lambda: tmp_path / "magpie")
        monkeypatch.setattr(tools, "resolve", lambda _: None)
        manager = build_device_tools(Event(), home)
        thread = Thread(target=refuse, daemon=True)
        thread.start()
        token = manager.start_tool_download(tool="magpie", approve=True)["operationId"]
        deadline = time.monotonic() + 15
        while manager.operation(token)["phase"] not in tools.TERMINAL and time.monotonic() < deadline:
            time.sleep(0.01)
        thread.join(10)
    assert manager.operation(token)["phase"] == "failed"
    assert manager.operation(token)["reason"] == "download"
    assert len(seen) == 1 and seen[0].startswith(b"CONNECT github.com:443 ")


def test_consent_details_use_the_pinned_version_and_exact_download_sizes():
    views = Path(__file__).resolve().parents[5] / "gui/src/features/model/impl/views"
    text = "\n".join((views / name).read_text(encoding="utf-8") for name in ("ToolInstall.tsx", "ToolRow.tsx"))
    assert tools.VERSION in text
    for size, _ in tools.RELEASES.values():
        assert str(size) in text.replace(",", "").replace("_", "").replace("，", "")


def test_release_pins_exactly_match_the_device_contract():
    contract = Path(__file__).resolve().parents[5] / "contract/identity/device-tools.md"
    rows = contract.read_text(encoding="utf-8").splitlines()
    assert [line for line in rows if line.startswith("| magpie-cli-")] == [
        f"| magpie-cli-{asset} | {size} | `{digest}` |"
        for asset, (size, digest) in tools.RELEASES.items()
    ]
    versions = {version for version, _, _ in tools.APPROVED_DOWNLOADS}
    assert [line for line in rows if line.startswith("批准直接下载的版本")] == [
        f"批准直接下载的版本：`{version}`。" for version in sorted(versions)
    ]


FOLDERS = (".local/bin", ".local", ".")


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """A user's own folders, with the account facts others_can_write reads."""
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    for name in FOLDERS:
        (home / name).chmod(0o755)
    gid = home.stat().st_gid
    user = SimpleNamespace(pw_name="ana", pw_uid=os.getuid(), pw_gid=gid)
    group = SimpleNamespace(gr_name="ana", gr_gid=gid, gr_mem=[])
    switch = tmp_path / "nsswitch.conf"
    switch.write_text("passwd: files\ngroup: files\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(home / ".local" / "bin"))
    monkeypatch.setattr(account, "_ACCOUNT_SOURCES", switch)
    monkeypatch.setattr(account, "_SSSD_CONFIG", tmp_path / "sssd")
    monkeypatch.setattr(pwd, "getpwuid", lambda _: user)
    monkeypatch.setattr(pwd, "getpwall", lambda: [user])
    monkeypatch.setattr(grp, "getgrgid", lambda _: group)
    monkeypatch.setattr(grp, "getgrall", lambda: [group])
    monkeypatch.setattr(os, "listxattr", lambda _: [], raising=False)
    return SimpleNamespace(home=home, group=group, target=home / ".local" / "bin" / "magpie")


@unix_only
@pytest.mark.parametrize("name", FOLDERS)
def test_a_folder_only_the_users_own_group_can_write_is_accepted(folders, name):
    (folders.home / name).chmod(0o775)
    assert tools.destination() == folders.target
    assert (folders.home / name).stat().st_mode & 0o777 == 0o775


@unix_only
@pytest.mark.parametrize("name", FOLDERS)
def test_a_folder_of_a_group_with_another_member_is_refused(folders, name):
    (folders.home / name).chmod(0o775)
    folders.group.gr_mem = ["ana", "ben"]
    assert tools.destination() is None


@unix_only
@pytest.mark.parametrize("name", FOLDERS)
def test_a_folder_everybody_can_write_is_refused(folders, name):
    (folders.home / name).chmod(0o757)
    assert tools.destination() is None


@unix_only
def test_a_group_the_enumeration_leaves_out_still_has_the_members_its_lookup_shows(folders, monkeypatch):
    (folders.home / ".local").chmod(0o775)
    folders.group.gr_mem = ["ben"]
    monkeypatch.setattr(grp, "getgrall", lambda: [])
    assert tools.destination() is None


@unix_only
def test_a_linked_folder_is_refused(folders):
    local = folders.home / ".local"
    local.rename(folders.home / "moved")
    local.symlink_to(folders.home / "moved")
    assert tools.destination() is None


@unix_only
def test_folder_bits_that_mean_nothing_keep_the_manual_guide(folders, monkeypatch):
    monkeypatch.setattr(tools, "posix_metadata_enforced", lambda: False)
    assert tools.destination() is None


def test_an_isolated_daemon_offers_only_the_manual_guide(tmp_path, monkeypatch, own_daemon_application):
    home = tmp_path / "home"
    state = home / "state"
    state.mkdir(parents=True)
    application = own_daemon_application(DaemonApplication(
        state_dir=state, socket_path=state / "daemon.sock",
        node_id="isolated-tools", owner="tools-owner", user_id=UNIT_USER_ID, mobe_home=home,
        **daemon_dependencies(),
    ))
    application.network_isolated = True
    on_machine(monkeypatch, "Linux", "x86_64")
    monkeypatch.setattr(tools, "resolve", lambda _: None)
    monkeypatch.setattr(tools, "destination", lambda: tmp_path / "magpie")
    monkeypatch.setattr(tools, "download", lambda *_: pytest.fail("download must not start"))
    manager = application.device_tools
    assert manager.inspect("magpie")["automatic"] is False
    with pytest.raises(ModelProviderError, match="tool_download_unavailable"):
        manager.start_tool_download(tool="magpie", approve=True)


class Trickle:
    """A line that hands out one packet at a time and takes its time over it."""

    def __init__(self, clock, packet, seconds, after=None):
        self.clock, self.packet, self.seconds, self.after = clock, packet, seconds, after
        self.reads = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def read(self, _):
        raise AssertionError("a whole block read hides cancel and the time limit")

    def read1(self, _):
        self.reads += 1
        self.clock[0] += self.seconds
        if self.after:
            self.after()
        chunk, self.packet = self.packet[:1], self.packet[1:]
        return chunk


@pytest.fixture
def trickle(install, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(tools, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))

    def run(seconds, *, size=4, cancel=False):
        job = tools.Install(Event())
        data = b"test"
        line = Trickle(clock, data, seconds, job.cancel if cancel else None)
        monkeypatch.setattr(tools, "release", lambda: ("linux-amd64", size, sha256(data).hexdigest()))
        monkeypatch.setattr(tools, "download", lambda *_: line)
        job.run()
        return job.snapshot(), line.reads

    return run


def test_cancel_is_seen_after_one_packet(trickle):
    receipt, reads = trickle(1.0, cancel=True)
    assert receipt["phase"] == "canceled" and reads == 1


def test_a_line_that_cannot_finish_in_time_is_stopped_at_the_first_checkpoint(trickle):
    receipt, reads = trickle(31.0, size=100_000)
    assert (receipt["phase"], receipt["reason"], reads) == ("failed", "slow", 1)


def test_a_slow_line_that_can_still_finish_is_left_alone(trickle):
    receipt, _ = trickle(31.0)
    assert receipt["phase"] == "installed"


def test_the_total_limit_is_seen_after_one_packet(trickle, monkeypatch):
    monkeypatch.setattr(tools, "DOWNLOAD_SECONDS", 20)
    receipt, reads = trickle(21.0)
    assert (receipt["phase"], receipt["reason"], reads) == ("failed", "slow", 1)


def test_a_body_that_ends_early_is_a_download_failure(install, monkeypatch):
    monkeypatch.setattr(tools, "download", lambda *_: BytesIO(b"te"))
    job = tools.Install(Event())
    job.run()
    assert (job.snapshot()["phase"], job.snapshot()["reason"]) == ("failed", "download")


@pytest.mark.parametrize("stage", ["folder", "write", "close"])
@pytest.mark.parametrize(("err", "reason"), [
    (errno.ENOSPC, "space"), (errno.EACCES, "destination"), (errno.EIO, "disk"),
    *([(errno.EDQUOT, "space")] if hasattr(errno, "EDQUOT") else []),
])
def test_install_distinguishes_space_permissions_and_other_write_errors(install, monkeypatch, stage, err, reason):
    failure = OSError(err, "private filesystem error")
    real_open = Path.open

    class FailingFile:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.handle.close()
            if stage == "close":
                raise failure

        def write(self, data):
            if stage == "write":
                raise failure
            return self.handle.write(data)

    def open_with_failure(path, mode="r", *args, **kwargs):
        handle = real_open(path, mode, *args, **kwargs)
        return FailingFile(handle) if mode == "xb" else handle

    def no_folder(**_):
        raise failure

    monkeypatch.setattr(Path, "open", open_with_failure)
    if stage == "folder":
        monkeypatch.setattr(tools, "tempfile", SimpleNamespace(TemporaryDirectory=no_folder))
    job = tools.Install(Event())
    job.run()
    receipt = job.snapshot()
    assert (receipt["phase"], receipt["reason"]) == ("failed", reason)
    assert "private filesystem error" not in str(receipt)
    assert not list(install.parent.iterdir())


@pytest.mark.parametrize("status", [404, 503])
def test_install_reports_an_http_error_as_server_failure(install, monkeypatch, status):
    def refuse(*_):
        raise HTTPError("https://example.invalid/download", status, "private upstream error", None, None)

    monkeypatch.setattr(tools, "download", refuse)
    job = tools.Install(Event())
    job.run()
    receipt = job.snapshot()
    assert (receipt["phase"], receipt["reason"]) == ("failed", "server")
    assert "private upstream error" not in str(receipt)
    assert not list(install.parent.iterdir())


def leftover(folder, name, *, age=3600, extra=False):
    stage = folder / name
    stage.mkdir()
    (stage / "magpie").write_bytes(b"half")
    if extra:
        (stage / "notes").write_bytes(b"keep")
    os.utime(stage, (time.time() - age,) * 2)
    return stage


@unix_only
def test_only_own_old_staging_folders_are_removed_before_an_install(install):
    folder = install.parent
    old = leftover(folder, ".mobe-magpie-abcd_123")
    kept = [
        leftover(folder, ".mobe-magpie-running1", age=0),
        leftover(folder, ".mobe-magpie-extra123", extra=True),
        leftover(folder, ".mobe-magpie-short"),
        leftover(folder, ".mobe-abcd1234"),
        leftover(folder, "mine"),
    ]
    (folder / ".mobe-magpie-linked12").symlink_to(folder / "mine")
    (folder / ".mobe-magpie-afile123").write_bytes(b"keep")
    job = tools.Install(Event())
    job.run()
    assert job.snapshot()["phase"] == "installed"
    assert not old.exists()
    assert all((stage / "magpie").read_bytes() == b"half" for stage in kept)
    assert (folder / ".mobe-magpie-linked12").is_symlink()
    assert (folder / ".mobe-magpie-afile123").read_bytes() == b"keep"


@unix_only
def test_a_staging_folder_of_another_user_is_not_touched(tmp_path, monkeypatch):
    old = leftover(tmp_path, ".mobe-magpie-abcd1234")
    uid = os.getuid()
    monkeypatch.setattr(tools, "current_uid", lambda: uid + 1)
    tools.remove_leftovers(tmp_path)
    assert (old / "magpie").read_bytes() == b"half"


def test_an_install_stages_under_the_name_that_cleanup_knows(install, monkeypatch):
    names = []

    def stream(*_):
        names.extend(item.name for item in install.parent.iterdir())
        return BytesIO(b"test")

    monkeypatch.setattr(tools, "download", stream)
    tools.Install(Event()).run()
    assert len(names) == 1 and tools.STAGING.fullmatch(names[0])


def github_certificate(folder):
    """A throwaway authority and one server certificate for the two download hosts."""
    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test authority")])
    ca_id = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())

    def build(name, public, ca):
        return (
            x509.CertificateBuilder().subject_name(name).issuer_name(ca_name).public_key(public)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(
                digital_signature=True, key_encipherment=not ca, key_cert_sign=ca, crl_sign=ca,
                content_commitment=False, data_encipherment=False, key_agreement=False,
                encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(public), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_id),
                           critical=False)
        )

    ca = build(ca_name, ca_key.public_key(), True).sign(ca_key, hashes.SHA256())
    hosts = [x509.DNSName("github.com"), x509.DNSName("release-assets.githubusercontent.com")]
    leaf = build(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "github.com")]), key.public_key(), False)
    leaf = leaf.add_extension(x509.SubjectAlternativeName(hosts), critical=False).sign(ca_key, hashes.SHA256())
    pem = serialization.Encoding.PEM
    (folder / "ca.pem").write_bytes(ca.public_bytes(pem))
    (folder / "server.pem").write_bytes(leaf.public_bytes(pem) + key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return folder / "ca.pem", folder / "server.pem"


def resolve_loopback_only(monkeypatch):
    lookups = []
    real_lookup = socket.getaddrinfo

    def loopback_only(host, port, *args, **kwargs):
        if host != "127.0.0.1":
            lookups.append(host)
            raise OSError("no name resolution in this test")
        return real_lookup(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", loopback_only)
    return lookups


def run_through(manager):
    token = manager.start_tool_download(tool="magpie", approve=True)["operationId"]
    deadline = time.monotonic() + 15
    while manager.operation(token)["phase"] not in tools.TERMINAL and time.monotonic() < deadline:
        time.sleep(0.01)
    return manager.operation(token)


@unix_only
def test_a_download_succeeds_through_the_proxy_and_its_redirect(install, tmp_path, monkeypatch):
    authority, server_pem = github_certificate(tmp_path)
    monkeypatch.setenv("SSL_CERT_FILE", str(authority))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(server_pem)
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    target = tmp_path / "bin" / "magpie"
    target.parent.mkdir()
    monkeypatch.setattr(tools, "destination", lambda: target)
    monkeypatch.setattr(tools, "download", real_download)
    tunnels = []
    answers = (
        b"HTTP/1.1 302 Found\r\nLocation: https://release-assets.githubusercontent.com/asset\r\n"
        b"Content-Length: 0\r\nConnection: close\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\ntest",
    )
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(10)

        def serve():
            for answer in answers:
                connection, _ = server.accept()
                connection.settimeout(10)
                tunnels.append(connection.recv(4096).split(b" ")[1])
                connection.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                with context.wrap_socket(connection, server_side=True) as secure:
                    secure.recv(4096)
                    secure.sendall(answer)

        proxy = DaemonProxy.for_home(home)
        proxy.set(expected_revision=proxy.read_settings()["revision"], mode="custom",
                  endpoint=f"http://127.0.0.1:{server.getsockname()[1]}", no_proxy=[])
        resolve_loopback_only(monkeypatch)
        thread = Thread(target=serve, daemon=True)
        thread.start()
        receipt = run_through(build_device_tools(Event(), home))
        thread.join(10)
    assert receipt["phase"] == "installed" and target.read_bytes() == b"test"
    assert tunnels == [b"github.com:443", b"release-assets.githubusercontent.com:443"]


@unix_only
@pytest.mark.parametrize("broken", ["unreadable-settings", "proxy-with-password"])
def test_a_broken_proxy_setting_fails_and_never_goes_direct(install, tmp_path, monkeypatch, caplog, capsys, broken):
    monkeypatch.setattr(tools, "download", real_download)
    home = tmp_path / "private-install-home"
    home.mkdir(mode=0o700)
    if broken == "unreadable-settings":
        settings = home / "daemon-proxy.json"
        settings.write_bytes(b"{")
        settings.chmod(0o600)
    else:
        for name in ("HTTPS_PROXY", "https_proxy"):
            monkeypatch.setenv(name, "http://someone:synthetic-proxy-password@127.0.0.1:1")
    lookups = resolve_loopback_only(monkeypatch)
    receipt = run_through(build_device_tools(Event(), home))
    assert (receipt["phase"], receipt["reason"]) == ("failed", "download")
    assert lookups == []
    captured = capsys.readouterr()
    for output in (str(receipt), caplog.text, captured.out, captured.err):
        assert home.name not in output
        assert "synthetic-proxy-password" not in output


@pytest.mark.parametrize("late, expected", [
    ("limit", ("failed", "slow")), ("cancel", ("canceled", "")),
])
def test_the_limit_and_cancel_are_checked_again_at_the_end_of_the_body(
    install, monkeypatch, late, expected,
):
    clock = [1000.0]
    monkeypatch.setattr(tools, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    job = tools.Install(Event())

    class SlowEnd(BytesIO):
        def read1(self, size=-1):
            chunk = super().read1(size)
            if not chunk and late == "limit":
                clock[0] += 601
            if not chunk and late == "cancel":
                job.cancel()
            return chunk

    monkeypatch.setattr(tools, "download", lambda *_: SlowEnd(b"test"))
    job.run()
    assert (job.snapshot()["phase"], job.snapshot()["reason"]) == expected
    assert not list(install.parent.iterdir())
