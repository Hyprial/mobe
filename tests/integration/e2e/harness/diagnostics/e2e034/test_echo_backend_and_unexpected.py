"""Offline tests for E2E-034 echo backend directory setup and unexpected-error tokens.

Decision record (E2E-034 echo backend directory and unexpected-error redaction, 2026-12-11):
- Placed in tests/integration/e2e/harness/diagnostics/e2e034/ because
  tests/integration/e2e/harness/diagnostics/ is already at the 7-file structural limit.
- Uses the real filesystem (tmp_path) and the real EchoBackend class; only daemon IPC
  (daemon_request), login, and CLI calls are faked, and every started EchoBackend and
  local test forwarder is closed in a finally block.
- Covers expose_and_connect_echo creating missing echo-<service> directories with mode
  0o700 and serving real TCP echo traffic through EchoBackend, ECHO_BACKEND_UNAVAILABLE
  on directory/socket creation OSError without path leaks, all 15 OSError path roles
  (plus filename2 fallback and unknown/missing errno), where= innermost contract/e2e
  frame extraction and hostile-name redaction, segment-level handlers (N1a, N1b, N2,
  and top-level main), and secret-free public RESULT tokens.
"""

from __future__ import annotations

import errno
import json
import re
import runpy
import socket
import socketserver
import stat
import struct
import sys
import tempfile
import threading
import types
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.daemon import NetworkProfile

ROOT = Path(__file__).resolve().parents[6]
RUNNER = ROOT / "contract/e2e/run-org-network-membership.py"
UNEXPECTED_MOD = ROOT / "contract/e2e/_org_network_membership_unexpected.py"
STAGING = "https://auth-staging.example.test"
PROD = "https://auth-prod.example.test"

TEST_ACCOUNTS = [
    {
        "username": "sentinel-user-zero",
        "email": "tester-1@example.invalid",
        "password": "sentinel-pass-zero-999",
    },
    {
        "username": "sentinel-user-one",
        "email": "tester-2@example.invalid",
        "password": "sentinel-pass-one-888",
    },
    {
        "username": "sentinel-user-two",
        "email": "tester-3@example.invalid",
        "password": "sentinel-pass-two-777",
    },
]

PUBLIC_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.<>:\[\]()=/-]+$")


@pytest.fixture(scope="module")
def runner() -> dict[str, Any]:
    return runpy.run_path(str(RUNNER))


def _load_unexpected() -> dict[str, Any]:
    return runpy.run_path(str(UNEXPECTED_MOD))


def _valid_env(tmp_path: Path) -> dict[str, str]:
    tailcat = tmp_path / "mobe-tailcat"
    labrelay = tmp_path / "mobe-tailcat-labrelay"
    tailcat.write_text("#!/bin/sh\n", encoding="utf-8")
    labrelay.write_text("#!/bin/sh\n", encoding="utf-8")
    tailcat.chmod(0o700)
    labrelay.chmod(0o700)
    payload = {"origin": STAGING, "accounts": TEST_ACCOUNTS}
    return {
        "MOBE_TAILCAT_BINARY": str(tailcat),
        "MOBE_TAILCAT_LABRELAY": str(labrelay),
        "MOBE_STAGING_ISSUER": STAGING,
        "MOBE_PROD_ISSUER": PROD,
        "MOBE_STAGING_ACCOUNTS_JSON": json.dumps(payload),
    }


def _apply_env(monkeypatch: pytest.MonkeyPatch, env: dict[str, str], tmp_path: Path) -> Path:
    for key in (
        "MOBE_TAILCAT_BINARY",
        "MOBE_TAILCAT_LABRELAY",
        "MOBE_STAGING_ISSUER",
        "MOBE_PROD_ISSUER",
        "MOBE_STAGING_ACCOUNTS_JSON",
        "MOBE_STAGING_IMAP_JSON",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    artifacts = tmp_path / "artifacts"
    monkeypatch.setenv("MOBE_E2E_ARTIFACTS", str(artifacts))
    return artifacts


def _proxy_v2_header(peer_key: str) -> bytes:
    peer_bytes = peer_key.encode("ascii")
    tlv = bytes([0xE0]) + struct.pack("!H", len(peer_bytes)) + peer_bytes
    return b"\r\n\r\n\x00\r\nQUIT\n" + bytes([0x21, 0x00]) + struct.pack("!H", len(tlv)) + tlv


class _ProxyV2UnixForwarder:
    """Tiny local TCP server that bridges TCP probes onto a real EchoBackend Unix socket."""

    def __init__(self, unix_socket_path: str, peer_key: str = "test-peer-key") -> None:
        header = _proxy_v2_header(peer_key)

        class _Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        class _Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                upstream.settimeout(3.0)
                try:
                    upstream.connect(unix_socket_path)
                    upstream.sendall(header)

                    def _pump(src: socket.socket, dst: socket.socket) -> None:
                        try:
                            while chunk := src.recv(65536):
                                dst.sendall(chunk)
                        except OSError:
                            return
                        finally:
                            try:
                                dst.shutdown(socket.SHUT_WR)
                            except OSError:
                                pass

                    worker = threading.Thread(target=_pump, args=(self.request, upstream), daemon=True)
                    worker.start()
                    _pump(upstream, self.request)
                    worker.join(timeout=3.0)
                except OSError:
                    return
                finally:
                    upstream.close()

        self._server = _Server(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=3.0)


def _identity(index: int, owner: str, user_id: str, device_id: str) -> Any:
    return SimpleNamespace(
        account_index=index,
        owner=owner,
        user_id=user_id,
        device_id=device_id,
        device=SimpleNamespace(owner=owner, device_id=device_id, client_public="", server_public=""),
    )


@contextmanager
def _socket_safe_root(tmp_path: Path, runner: dict[str, Any]) -> Iterator[Path]:
    candidate = tmp_path / "r"
    if len(str(candidate / "echo-probe-a-to-b" / "echo-bridge.sock").encode("utf-8")) < 104:
        candidate.mkdir(exist_ok=True)
        yield candidate
        return
    with tempfile.TemporaryDirectory(prefix="mobe-t-", dir=runner["short_temp_root"]()) as short_dir:
        yield Path(short_dir)


def test_expose_and_connect_echo_creates_missing_dir_and_echoes_over_real_backend(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    expose = runner["expose_and_connect_echo"]
    probes_globals = expose.__globals__
    service_name = "probe-a-to-b"

    with _socket_safe_root(tmp_path, runner) as root:
        expected_dir = root / f"echo-{service_name}"
        assert not expected_dir.exists()

        server_daemon = runner["IsolatedDaemon"](Path(sys.executable), root / "shared-a", "dev-a")
        client_daemon = runner["IsolatedDaemon"](Path(sys.executable), root / "shared-b", "dev-b")
        client_id = _identity(1, "owner-b", "ou_b", "d." + "b" * 32)

        forwarders: list[_ProxyV2UnixForwarder] = []
        exposed_by_service: dict[str, tuple[int, _ProxyV2UnixForwarder]] = {}
        last_exposed: list[tuple[int, _ProxyV2UnixForwarder]] = []

        def fake_daemon_request(_daemon: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
            if method == "network.expose":
                target = str(params["target"])
                assert target.startswith("unix:")
                fwd = _ProxyV2UnixForwarder(target.removeprefix("unix:"))
                forwarders.append(fwd)
                last_exposed.append((int(params["port"]), fwd))
                return {"exposure": {"port": params["port"]}}
            if method == "service.grant":
                remote_port, fwd = last_exposed[-1]
                exposed_by_service[str(params["serviceName"])] = (remote_port, fwd)
                return {"ok": True}
            if method == "service.guide":
                remote_port, _fwd = exposed_by_service[str(params["name"])]
                return {"entry": {"remotePort": remote_port}}
            if method == "service.connect":
                _remote_port, fwd = exposed_by_service[str(params["name"])]
                return {"service": {"localPort": fwd.port}}
            raise AssertionError(f"unexpected IPC method: {method}")

        monkeypatch.setitem(probes_globals, "daemon_request", fake_daemon_request)

        backend = None
        try:
            backend, remote_port, local_port = expose(
                root,
                server_daemon,
                client_daemon,
                client_id,
                "org-demo",
                service_name,
                step="step3-postjoin",
            )
            assert expected_dir.is_dir()
            assert stat.S_IMODE(expected_dir.stat().st_mode) == 0o700
            assert remote_port > 0 and local_port > 0
            assert backend.accepted_count >= 1
            assert backend.tcp_echo_count >= 1
            assert runner["probe_echo"](local_port, b"second-real-echo") == "echo"
            assert backend.tcp_echo_count >= 2
        finally:
            if backend is not None:
                backend.close()
            for fwd in forwarders:
                fwd.close()


def test_expose_and_connect_echo_raises_unavailable_without_path_when_dir_blocked(
    runner: dict[str, Any],
    tmp_path: Path,
) -> None:
    expose = runner["expose_and_connect_echo"]
    ScenarioFailure = runner["ScenarioFailure"]
    SegmentVerdict = runner["SegmentVerdict"]
    format_result_line = runner["format_result_line"]

    root = tmp_path / "secret-run-root-path"
    root.mkdir()
    service_name = "probe-a-to-b"
    blocker = root / f"echo-{service_name}"
    blocker.write_text("regular-file-blocking-dir", encoding="utf-8")

    server_daemon = runner["IsolatedDaemon"](Path(sys.executable), root / "shared-a", "dev-a")
    client_daemon = runner["IsolatedDaemon"](Path(sys.executable), root / "shared-b", "dev-b")
    client_id = _identity(1, "owner-b", "ou_b", "d." + "b" * 32)

    with pytest.raises(ScenarioFailure) as exc_info:
        expose(
            root,
            server_daemon,
            client_daemon,
            client_id,
            "org-demo",
            service_name,
            step="step3-postjoin",
        )

    err = exc_info.value
    assert err.step == "step3-postjoin"
    assert err.item == f"{service_name}.echo-backend"
    assert err.code == "ECHO_BACKEND_UNAVAILABLE"
    assert err.detail == "errno=EEXIST"

    verdict = SegmentVerdict("N1b", "FAIL", step=err.step, item=err.item, code=err.code, detail=err.detail)
    line = format_result_line(verdict)
    assert "code=ECHO_BACKEND_UNAVAILABLE" in line
    assert "errno=EEXIST" in line
    for forbidden in (str(tmp_path), str(root), str(blocker), "secret-run-root-path"):
        assert forbidden not in str(err)
        assert forbidden not in err.detail
        assert forbidden not in line


@pytest.mark.parametrize(
    ("role_name", "path_builder"),
    [
        ("sidecar-binary", lambda ctx: ctx["sidecar"]),
        ("labrelay-binary", lambda ctx: ctx["labrelay"]),
        ("mobe-binary", lambda ctx: ctx["mobe"]),
        ("evidence-dir", lambda ctx: ctx["artifacts"] / "e2e-034-evidence-20261211.json"),
        ("daemon-socket", lambda ctx: ctx["run_root"] / "shared-a" / "state" / "daemon.sock"),
        ("sidecar-address", lambda ctx: ctx["run_root"] / "shared-a" / "home" / "state" / "tailcat" / "address"),
        ("membership-store", lambda ctx: ctx["run_root"] / "shared-a" / "home" / "tailnet" / "membership.json"),
        ("node-id", lambda ctx: ctx["run_root"] / "shared-a" / "home" / "node-id"),
        ("echo-socket", lambda ctx: ctx["run_root"] / "echo-probe-a-to-b" / "echo-bridge.sock"),
        ("probe-context", lambda ctx: ctx["run_root"] / "shared-a" / "probe-context-7.md"),
        ("daemon-home", lambda ctx: ctx["run_root"] / "shared-a" / "home" / "profile.json"),
        ("daemon-state", lambda ctx: ctx["run_root"] / "shared-a" / "state" / "daemon-launch.log"),
        ("run-root", lambda ctx: ctx["run_root"] / "echo-probe-a-to-b"),
        ("none", lambda _ctx: None),
        ("other", lambda ctx: ctx["outside"]),
    ],
)
def test_unexpected_oserror_role_classification_covers_every_role_without_leaking_path(
    runner: dict[str, Any],
    tmp_path: Path,
    role_name: str,
    path_builder: Any,
) -> None:
    unexpected = _load_unexpected()
    PathContext = unexpected["PathContext"]
    format_detail = unexpected["format_unexpected_error_detail"]
    SegmentVerdict = runner["SegmentVerdict"]
    format_result_line = runner["format_result_line"]

    locations = {
        "sidecar": tmp_path / "bins-unique" / "mobe-tailcat",
        "labrelay": tmp_path / "bins-unique" / "mobe-tailcat-labrelay",
        "mobe": tmp_path / "bins-unique" / "mobe-exe",
        "artifacts": tmp_path / "evidence-unique",
        "run_root": tmp_path / "mobe-e2e-034-unique",
        "outside": tmp_path / "unrelated-unique" / "secret-file.dat",
    }
    ctx = PathContext(
        sidecar_binary=locations["sidecar"],
        labrelay_binary=locations["labrelay"],
        mobe_binary=locations["mobe"],
        evidence_dir=locations["artifacts"],
        run_root=locations["run_root"],
    )
    target_path = path_builder(locations)
    err = (
        FileNotFoundError(errno.ENOENT, "No such file or directory")
        if target_path is None
        else FileNotFoundError(errno.ENOENT, "No such file or directory", str(target_path))
    )

    detail = format_detail(err, ctx)
    assert detail == f"errno=ENOENT role={role_name} where=outside-runner"
    assert "\n" not in detail
    assert len(detail.split(" ")) == 3

    verdict = SegmentVerdict(
        "N1b",
        "FAIL",
        step="execution",
        item="unexpected",
        code=runner["unexpected_error_code"](err),
        detail=detail,
    )
    line = format_result_line(verdict)
    assert f"errno=ENOENT role={role_name} where=outside-runner" in line
    assert str(tmp_path) not in line
    for unique_segment in ("bins-unique", "evidence-unique", "mobe-e2e-034-unique", "unrelated-unique", "secret-file.dat"):
        assert unique_segment not in line
    if target_path is not None:
        assert str(target_path) not in line


def test_unexpected_oserror_filename2_and_unknown_errno_redaction(tmp_path: Path) -> None:
    unexpected = _load_unexpected()
    PathContext = unexpected["PathContext"]
    format_detail = unexpected["format_unexpected_error_detail"]

    run_root = tmp_path / "run-root"
    outside = tmp_path / "outside" / "src.tmp"
    dest = run_root / "shared-a" / "home" / "node-id"
    ctx = PathContext(run_root=run_root)

    err_fn2 = OSError(errno.EXDEV, "Invalid cross-device link", str(outside), None, str(dest))
    detail_fn2 = format_detail(err_fn2, ctx)
    assert detail_fn2 == "errno=EXDEV role=node-id where=outside-runner"
    assert str(outside) not in detail_fn2 and str(dest) not in detail_fn2

    err_missing_errno = OSError("plain os error without errno")
    assert format_detail(err_missing_errno, ctx) == "errno=[redacted] role=none where=outside-runner"

    err_unknown_errno = OSError(999999, "unknown errno", str(dest))
    assert format_detail(err_unknown_errno, ctx) == "errno=[redacted] role=node-id where=outside-runner"


def test_where_token_identifies_innermost_runner_frame_outside_runner_and_redacts_hostile_names(
    runner: dict[str, Any],
) -> None:
    unexpected = _load_unexpected()
    extract_where = unexpected["extract_where_token"]
    format_detail = unexpected["format_unexpected_error_detail"]

    try:
        raise RuntimeError("raised in test module")
    except RuntimeError as outside_err:
        assert extract_where(outside_err) == "outside-runner"
        assert format_detail(outside_err) == "where=outside-runner"

    assert extract_where(RuntimeError("never raised")) == "outside-runner"

    assert_no_peer = runner["assert_no_peer_state"]

    class _BoomDaemon:
        def __init__(self) -> None:
            self.root = Path("/nonexistent-path")

        def ps(self) -> dict[str, Any]:
            raise RuntimeError("ps boom")

    probes_globals = assert_no_peer.__globals__
    orig_req = probes_globals["daemon_request"]
    probes_globals["daemon_request"] = lambda *_a, **_kw: {"orgs": []}
    try:
        try:
            assert_no_peer(_BoomDaemon(), step="step1", item="device-a")
        except RuntimeError as runner_err:
            assert extract_where(runner_err) == "_org_network_membership_probes.assert_no_peer_state"
            assert format_detail(runner_err) == "where=_org_network_membership_probes.assert_no_peer_state"
    finally:
        probes_globals["daemon_request"] = orig_req

    for hostile_name in (
        "bad name with spaces",
        "path/with/slashes",
        "email@example.invalid",
        "x" * 100,
        "non_ascii_\u00e9",
    ):
        source = "def target():\n    raise ValueError('hostile')\n"
        compiled = compile(source, str(ROOT / "contract/e2e/fake_runner_helper.py"), "exec")
        ns: dict[str, Any] = {}
        exec(compiled, ns)
        fn = ns["target"]
        renamed_code = fn.__code__.replace(co_qualname=hostile_name)
        renamed_fn = types.FunctionType(renamed_code, ns)
        try:
            renamed_fn()
        except ValueError as hostile_err:
            assert extract_where(hostile_err) == "[redacted]"
            assert format_detail(hostile_err) == "where=[redacted]"


def _write_membership_store(home: Path, space_id: str, member_devices: list[str]) -> None:
    store = home / "tailnet" / "membership.json"
    store.parent.mkdir(parents=True, exist_ok=True)
    members = {
        dev: {
            "deviceId": dev,
            "state": "active",
            "clientPublicByServer": {"nodekey:srv": f"nodekey:derived-{dev}"},
        }
        for dev in member_devices
    }
    doc = {
        "schemaVersion": 1,
        "tailnets": {
            space_id: {
                "tailnetId": space_id,
                "closed": False,
                "members": members,
            }
        },
    }
    store.write_text(json.dumps(doc), encoding="utf-8")


def _build_boundary_harness(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    fail_on_method: str,
    fail_daemon_name: str,
    fail_path_fn: Any,
) -> tuple[list[_ProxyV2UnixForwarder], dict[str, Any]]:
    main_globals = runner["main"].__globals__
    probes_globals = runner["expose_and_connect_echo"].__globals__

    space_id = "sp-test-e2e034"
    joined_daemons: set[str] = set()
    seeded_challenges: dict[str, tuple[str, str, int]] = {}
    forwarders: list[_ProxyV2UnixForwarder] = []
    exposed_by_service: dict[str, tuple[int, _ProxyV2UnixForwarder]] = {}
    last_exposed: list[tuple[int, _ProxyV2UnixForwarder]] = []
    daemons_by_name: dict[str, Any] = {}

    class _FakeBoundaryDaemon:
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable = executable
            self.root = root
            self.name = name
            self.node_id = name
            self.env: dict[str, str] = {}
            self.root.mkdir(parents=True, exist_ok=True)
            daemons_by_name[name] = self

        def start(self) -> None:
            addr = self.root / "home" / "state" / "tailcat" / "address"
            addr.parent.mkdir(parents=True, exist_ok=True)
            addr.write_text(f"tc-addr-{self.name}", encoding="utf-8")
            (self.root / "state").mkdir(parents=True, exist_ok=True)

        def stop(self) -> None:
            return None

        def wait_stopped(self) -> None:
            return None

        def ps(self) -> dict[str, Any]:
            if self.name not in joined_daemons:
                return {
                    "forwarding": {
                        "readiness": {"sidecar": True, "control": True, "member": False},
                        "slots": {"poolSize": 32, "free": 32, "assigned": []},
                        "peers": [],
                    }
                }
            peers = [
                d.node_id
                for name, d in daemons_by_name.items()
                if name in joined_daemons and name != self.name
            ]
            return {
                "forwarding": {
                    "readiness": {"sidecar": True, "control": True, "member": True},
                    "slots": {
                        "poolSize": 32,
                        "free": max(0, 32 - len(peers)),
                        "assigned": [{"slot": idx, "peer": peer} for idx, peer in enumerate(peers)],
                    },
                    "peers": [{"peer": peer, "dialed": True} for peer in peers],
                }
            }

        def command(self, *args: str) -> dict[str, Any]:
            if args[:2] == ("org", "create"):
                joined_daemons.add(self.name)
                _sync_stores()
                return {"ok": True, "devicePublished": True, "spaceId": space_id}
            if args[:3] == ("org", "context", "import"):
                text = Path(args[3]).read_text(encoding="utf-8")
                pub_match = re.search(r"publisher:\s*(\S+)", text)
                ver_match = re.search(r"version:\s*(\d+)", text)
                assert pub_match is not None and ver_match is not None
                seeded_challenges[self.name] = (self.node_id, pub_match.group(1), int(ver_match.group(1)))
                return {"ok": True, "adopted": True}
            raise AssertionError(f"unexpected CLI command: {args}")

    def _sync_stores() -> None:
        devs = [daemons_by_name[name].node_id for name in sorted(joined_daemons)]
        for name in joined_daemons:
            _write_membership_store(daemons_by_name[name].root / "home", space_id, devs)

    login_counter = [0]

    def fake_login(daemon: Any, _profile: Any, _binary: str, account: Any, **_kw: Any) -> Any:
        login_counter[0] += 1
        idx = account.index
        dev_id = f"d.{login_counter[0]:032x}"
        daemon.node_id = dev_id
        return _identity(idx, f"owner-{idx}", f"ou_{idx}", dev_id)

    def fake_daemon_request(daemon: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        if method == fail_on_method and daemon.name == fail_daemon_name:
            raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(fail_path_fn(daemon)))
        if method == "org.list":
            return {"orgs": [{"name": "org-demo"}] if daemon.name in joined_daemons else []}
        if method == "org.fetch":
            if daemon.name not in joined_daemons:
                return {"receivedCount": 0, "candidates": []}
            candidates = [
                {"source": src, "publisher": pub, "version": ver}
                for name, (src, pub, ver) in seeded_challenges.items()
                if name in joined_daemons and name != daemon.name
            ]
            return {"receivedCount": len(candidates), "candidates": candidates}
        if method == "org.request_policy.set":
            return {"ok": True}
        if method == "org.address":
            return {"address": "org-addr-test"}
        if method == "org.request":
            joined_daemons.add(daemon.name)
            _sync_stores()
            return {"ok": True, "spaceId": space_id}
        if method == "network.expose":
            target = str(params["target"])
            assert target.startswith("unix:")
            fwd = _ProxyV2UnixForwarder(target.removeprefix("unix:"))
            forwarders.append(fwd)
            last_exposed.append((int(params["port"]), fwd))
            return {"exposure": {"port": params["port"]}}
        if method == "service.grant":
            remote_port, fwd = last_exposed[-1]
            exposed_by_service[str(params["serviceName"])] = (remote_port, fwd)
            return {"ok": True}
        if method == "service.guide":
            remote_port, _fwd = exposed_by_service[str(params["name"])]
            return {"entry": {"remotePort": remote_port}}
        if method == "service.connect":
            _remote_port, fwd = exposed_by_service[str(params["name"])]
            return {"service": {"localPort": fwd.port}}
        if method == "org.delete":
            return {"ok": True}
        raise AssertionError(f"unexpected daemon_request: {method} on {daemon.name}")

    monkeypatch.setitem(main_globals, "IsolatedDaemon", _FakeBoundaryDaemon)
    monkeypatch.setitem(main_globals, "staging_login_account", fake_login)
    monkeypatch.setitem(main_globals, "PROBE_WINDOW_SECONDS", 0.05)
    monkeypatch.setitem(main_globals, "daemon_request", fake_daemon_request)
    monkeypatch.setitem(probes_globals, "daemon_request", fake_daemon_request)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_configure_tailcat", lambda *_a, **_kw: None)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_read_address", lambda d: (d.root / "home" / "state" / "tailcat" / "address").read_text(encoding="utf-8").strip())
    return forwarders, {"daemons": daemons_by_name}


def test_segment_n1b_unexpected_file_not_found_emits_tokens_blocks_n2_and_records_evidence(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")
    with _socket_safe_root(tmp_path, runner) as root:
        forwarders, _state = _build_boundary_harness(
            runner,
            monkeypatch,
            tmp_path,
            fail_on_method="network.expose",
            fail_daemon_name="shared-a",
            fail_path_fn=lambda d: d.root / "state" / "daemon.sock",
        )
        try:
            v_n1b, v_n2, ev_n1b, ev_n2 = runner["_run_n1b_and_n2"](
                root,
                Path(sys.executable),
                config,
                profile,
                {"host": "127.0.0.1"},
                runner["ProbeCounter"](),
                set(),
            )
        finally:
            for fwd in forwarders:
                fwd.close()

        line_n1b = runner["format_result_line"](v_n1b)
        line_n2 = runner["format_result_line"](v_n2)

        assert v_n1b.status == "FAIL"
        assert v_n1b.code == "UNEXPECTED_FileNotFoundError"
        assert "code=UNEXPECTED_FileNotFoundError" in line_n1b
        assert "errno=ENOENT role=daemon-socket where=_org_network_membership_probes.expose_and_connect_echo" in line_n1b
        assert ev_n1b["detail"] == v_n1b.detail
        assert str(root) not in line_n1b
        assert str(root) not in json.dumps(ev_n1b)

        assert v_n2.status == "BLOCKED"
        assert line_n2.startswith("RESULT N2 BLOCKED ") and "prerequisite=N1b" in line_n2
        assert ev_n2["verdict"] == "BLOCKED"


def test_segment_n1a_unexpected_file_not_found_emits_tokens_and_records_evidence(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")
    root = tmp_path / "n1a-run-root"
    root.mkdir()
    forwarders, _state = _build_boundary_harness(
        runner,
        monkeypatch,
        tmp_path,
        fail_on_method="org.address",
        fail_daemon_name="n1a-a",
        fail_path_fn=lambda d: d.root / "home" / "tailnet" / "membership.json",
    )
    try:
        v_n1a, ev_n1a = runner["_run_n1a"](
            root,
            Path(sys.executable),
            config,
            profile,
            {"host": "127.0.0.1"},
            runner["ProbeCounter"](),
            set(),
        )
    finally:
        for fwd in forwarders:
            fwd.close()

    line_n1a = runner["format_result_line"](v_n1a)
    assert v_n1a.status == "FAIL"
    assert v_n1a.code == "UNEXPECTED_FileNotFoundError"
    assert "code=UNEXPECTED_FileNotFoundError" in line_n1a
    assert "errno=ENOENT role=membership-store where=_org_network_membership_probes.create_accepting_root_org" in line_n1a
    assert ev_n1a["detail"] == v_n1a.detail
    assert str(root) not in line_n1a
    assert str(root) not in json.dumps(ev_n1a)


def test_segment_n2_unexpected_file_not_found_emits_tokens_and_records_evidence(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")
    with _socket_safe_root(tmp_path, runner) as root:
        forwarders, _state = _build_boundary_harness(
            runner,
            monkeypatch,
            tmp_path,
            fail_on_method="org.leave",
            fail_daemon_name="shared-c",
            fail_path_fn=lambda d: d.root / "state" / "daemon.sock",
        )
        try:
            v_n1b, v_n2, ev_n1b, ev_n2 = runner["_run_n1b_and_n2"](
                root,
                Path(sys.executable),
                config,
                profile,
                {"host": "127.0.0.1"},
                runner["ProbeCounter"](),
                set(),
            )
        finally:
            for fwd in forwarders:
                fwd.close()

        line_n2 = runner["format_result_line"](v_n2)
        assert v_n1b.status == "PASS"
        assert ev_n1b["postJoinTcpBidirectional"] is True
        assert v_n2.status == "FAIL"
        assert v_n2.code == "UNEXPECTED_FileNotFoundError"
        assert "code=UNEXPECTED_FileNotFoundError" in line_n2
        assert "errno=ENOENT role=daemon-socket where=_org_network_membership_probes.leave_preview_and_confirm" in line_n2
        assert ev_n2["detail"] == v_n2.detail
        assert str(root) not in line_n2
        assert str(root) not in json.dumps(ev_n2)


def test_main_top_level_unexpected_oserror_emits_public_tokens_only_and_hides_paths_and_secrets(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = _valid_env(tmp_path)
    artifacts = _apply_env(monkeypatch, env, tmp_path)
    sidecar_path = env["MOBE_TAILCAT_BINARY"]

    def exploding_execute(_config: Any) -> Any:
        raise FileNotFoundError(
            errno.ENOENT,
            f"cannot exec {TEST_ACCOUNTS[0]['email']} {TEST_ACCOUNTS[0]['password']}",
            sidecar_path,
        )

    monkeypatch.setitem(runner["main"].__globals__, "_execute_staging", exploding_execute)
    rc = runner["main"]([])
    assert rc == 1
    captured = capsys.readouterr()
    lines = [line for line in captured.out.splitlines() if line.startswith("RESULT ")]
    assert len(lines) == 3

    expected_detail = "errno=ENOENT role=sidecar-binary where=run-org-network-membership.main.<locals>._run_bounded"
    for line in lines:
        assert "code=UNEXPECTED_FileNotFoundError" in line
        assert line.endswith(expected_detail)
        for token in line.split(" "):
            assert PUBLIC_TOKEN_RE.fullmatch(token) is not None, f"non-public token: {token!r}"
        assert str(tmp_path) not in line
        assert sidecar_path not in line
        assert "tester-1" not in line
        assert "sentinel-pass-zero-999" not in line

    evidence_obj = json.loads(next(artifacts.glob("e2e-034-evidence-*.json")).read_text(encoding="utf-8"))
    assert evidence_obj["detail"] == expected_detail
    assert str(tmp_path) not in json.dumps(evidence_obj)
