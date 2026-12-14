"""Offline tests for E2E-034 echo backend directory setup and unexpected-error tokens.

Decision record (E2E-034 echo backend directory and unexpected-error redaction, 2026-12-11; F2 reconciliation, 2026-12-14):
- Placed in tests/integration/e2e/harness/diagnostics/e2e034/ because
  tests/integration/e2e/harness/diagnostics/ is already at the 7-file structural limit.
- Uses the real filesystem (tmp_path) and the real EchoBackend class; only daemon IPC
  (daemon_request), login, registry calls, and CLI calls are faked, and every started
  EchoBackend and local test forwarder is closed in a finally block.
- Covers expose_and_connect_echo creating missing echo-<service> directories with mode
  0o700 and serving real TCP echo traffic through EchoBackend, ECHO_BACKEND_UNAVAILABLE
  on directory/socket creation OSError without path leaks, where= innermost contract/e2e
  frame extraction, segment-level unexpected-error handlers (S1, S6 expose/leave, and
  top-level 6-segment main), canonical D4 mobe-org:v2 fixtures, and secret-free public
  RESULT tokens.
"""

from __future__ import annotations

import base64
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
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.daemon import NetworkProfile
from tests.integration.e2e.harness.diagnostics.e2e034.test_daemon_request_schemas import (
    assert_valid_daemon_request_params,
)

ROOT = Path(__file__).resolve().parents[6]
RUNNER = ROOT / "contract/e2e/run-org-network-membership.py"
SEG_CORE = ROOT / "contract/e2e/_org_network_membership_segments_core.py"
SEG_REG = ROOT / "contract/e2e/_org_network_membership_segments_registry.py"
STAGING = "https://auth-staging.example.test"
PROD = "https://auth-prod.example.test"
BOUNDARY_SPACE_ID = "11111111-1111-4111-8111-111111111111"
TEST_NODEKEY = "nodekey:" + "01" * 32
TEST_MAILBOX_ID = "abcdefghijklmnopqrstuv"


def _encode_v2_address(org_id: str, *, issuer: str = STAGING) -> str:
    payload = {
        "authorityServerPublic": TEST_NODEKEY,
        "issuer": issuer,
        "mailboxId": TEST_MAILBOX_ID,
        "orgId": org_id,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "mobe-org:v2:" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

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


def _stub_default_lifecycle(runner: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    def prepared(tracker: Any, config: Any, **_kwargs: Any) -> dict[str, Any]:
        for account in config.accounts:
            tracker.record_preexisting(account.index, None)
        return {}

    main_globals = runner["main"].__globals__
    monkeypatch.setitem(main_globals, "prepare_staging_defaults", prepared)
    monkeypatch.setitem(main_globals, "verify_final_defaults", lambda *_a, **_kw: {})
    monkeypatch.setitem(main_globals["run_s1"].__globals__, "wait_for_s1_default_pair", lambda *_a, **_kw: None)


def _install_s2_double(run: Any, monkeypatch: pytest.MonkeyPatch, default_uuid: str) -> Any:
    seg_globals = run.__globals__
    probes_globals = seg_globals["probe_neighbors_reachable"].__globals__
    topo_globals = seg_globals["read_org_seat_snapshot"].__globals__
    daemons: dict[str, Any] = {}
    seeded: dict[str, tuple[str, str, int]] = {}
    login_count = [0]
    delayed_post_reads = [2]
    default_row = {"id": default_uuid, "type": "personal", "creator": "ou_0", "joinAddress": _encode_v2_address(default_uuid)}
    active_default: dict[str, dict[str, Any] | None] = {"row": None}
    deleted: list[str] = []

    class _Daemon:
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable, self.root, self.name, self.node_id, self.env = executable, root, name, name, {}
            self.root.mkdir(parents=True, exist_ok=True)
            daemons[name] = self

        def start(self) -> None:
            addr = self.root / "home" / "state" / "tailcat" / "address"
            addr.parent.mkdir(parents=True, exist_ok=True)
            addr.write_text(f"tc-addr-{self.name}", encoding="utf-8")
            authority_id = daemons["s2-d2"].node_id
            role = "authority" if self.name == "s2-d2" else "member"
            members = {d.node_id: {"deviceId": d.node_id, "state": "active"} for d in daemons.values()}
            store = self.root / "home" / "tailnet" / "membership.json"
            store.parent.mkdir(parents=True, exist_ok=True)
            row = {"role": role, "authorityDeviceId": authority_id, "authority": {"deviceId": authority_id}, "tailnetId": default_uuid, "closed": False, "members": members}
            store.write_text(json.dumps({"tailnets": {default_uuid: row}}), encoding="utf-8")

        def stop(self) -> None:
            return None

        def wait_stopped(self) -> None:
            return None

        def ps(self) -> dict[str, Any]:
            peers = [d.node_id for n, d in daemons.items() if n != self.name]
            return {"forwarding": {"readiness": {"sidecar": True, "control": True, "member": True}, "slots": {"poolSize": 32, "free": 32 - len(peers), "assigned": [{"slot": i, "peer": p} for i, p in enumerate(peers)]}, "peers": [{"peer": p, "dialed": True} for p in peers]}}

        def command(self, *args: str, exits: tuple[int, ...] = (0,)) -> dict[str, Any]:
            if args[:3] == ("org", "context", "import"):
                text = Path(args[3]).read_text(encoding="utf-8")
                pub_m, ver_m = re.search(r"publisher:\s*(\S+)", text), re.search(r"version:\s*(\d+)", text)
                assert pub_m and ver_m
                seeded[self.name] = (self.node_id, pub_m.group(1), int(ver_m.group(1)))
                return {"ok": True, "adopted": True}
            raise AssertionError(f"unexpected CLI command: {args}")

    def fake_login(daemon: Any, _profile: Any, _binary: str, account: Any, **_kw: Any) -> Any:
        login_count[0] += 1
        active_default["row"] = default_row
        daemon.node_id = f"d.s2{login_count[0]:030x}"
        return _identity(account.index, "owner-0", "ou_0", daemon.node_id)

    def fake_get_default(*_a: Any, **kw: Any) -> tuple[int, dict[str, Any] | None]:
        delayed = kw.get("step") == "step2-registry" and delayed_post_reads[0] > 0
        if delayed:
            delayed_post_reads[0] -= 1
        row = None if delayed else active_default["row"]
        status = 404 if row is None else 200
        if kw.get("on_status") is not None:
            kw["on_status"](status)
        return status, row

    def fake_request(daemon: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        if method == "org.list":
            rows = [{"org": "personal-0", "spaceId": default_uuid, "role": "owner", "devices": 2}]
            return {"orgs": rows}
        if method == "orgfs.members":
            return {"members": [{"space_id": default_uuid, "user": "user:owner-0", "mode": "rw", "added_by": "user:owner-0", "added_at": "2026-12-14T02:00:00Z"}]}
        if method == "orgfs.ls":
            return {"nodes": [{"name": f"{d.node_id}.json", "deleted": False} for d in daemons.values()]}
        if method == "org.fetch":
            cands = [{"source": src, "publisher": pub, "version": ver} for n, (src, pub, ver) in seeded.items() if n != daemon.name]
            return {"receivedCount": len(cands), "candidates": cands}
        if method == "org.request_policy.set":
            return {"ok": True}
        if method == "org.delete":
            if params.get("confirmed") is not True:
                return {"phase": "pending-confirmation", "operationId": "op-s2-del"}
            deleted.append(daemon.name)
            return {"phase": "complete", "confirmed": True, "operationId": "op-s2-del"}
        raise AssertionError(f"unexpected daemon_request: {method}")

    def registry_delete(*_args: Any, **_kwargs: Any) -> tuple[int, dict[str, Any]]:
        active_default["row"] = None
        return 200, {"id": default_uuid, "deleted": True}

    monkeypatch.setitem(seg_globals, "IsolatedDaemon", _Daemon)
    monkeypatch.setitem(seg_globals, "staging_login_account", fake_login)
    monkeypatch.setitem(seg_globals, "mint_mobe_access_token", lambda *_a, **_kw: "tok-s2-secret")
    monkeypatch.setitem(seg_globals, "registry_get_default", fake_get_default)
    monkeypatch.setitem(seg_globals, "registry_list_orgs", lambda *_a, **_kw: [default_row])
    tracker_globals = seg_globals["RunDefaultTracker"].__init__.__globals__
    monkeypatch.setitem(tracker_globals, "registry_delete_org", registry_delete)
    monkeypatch.setitem(tracker_globals, "verified_account_uid", lambda *_a, **_kw: "ou_0")
    for globals_map in (seg_globals, probes_globals, topo_globals):
        monkeypatch.setitem(globals_map, "daemon_request", fake_request)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_configure_tailcat", lambda *_a, **_kw: None)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_read_address", lambda d: (d.root / "home/state/tailcat/address").read_text(encoding="utf-8").strip())
    return SimpleNamespace(protected={"tok-s2-secret", "private-upstream-row"}, active_default=active_default, default_row=default_row, deleted=deleted)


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
            assert_valid_daemon_request_params(method, params)
            if method == "network.expose":
                target = str(params["target"])
                assert target.startswith("unix:")
                fwd = _ProxyV2UnixForwarder(target.removeprefix("unix:"))
                forwarders.append(fwd)
                last_exposed.append((int(params["port"]), fwd))
                return {"exposure": {"port": params["port"]}}
            if method == "service.grant":
                remote_port, fwd = last_exposed[-1]
                exposed_by_service[str(params["name"])] = (remote_port, fwd)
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
    assert err.detail == "stage=directory errno=EEXIST"

    verdict = SegmentVerdict("N1b", "FAIL", step=err.step, item=err.item, code=err.code, detail=err.detail)
    line = format_result_line(verdict)
    assert "code=ECHO_BACKEND_UNAVAILABLE" in line
    assert "stage=directory errno=EEXIST" in line
    for forbidden in (str(tmp_path), str(root), str(blocker), "secret-run-root-path"):
        assert forbidden not in str(err)
        assert forbidden not in err.detail
        assert forbidden not in line


def test_expose_and_connect_echo_raises_backend_stage_without_path_when_bind_fails(
    runner: dict[str, Any],
    tmp_path: Path,
) -> None:
    expose = runner["expose_and_connect_echo"]
    ScenarioFailure = runner["ScenarioFailure"]
    SegmentVerdict = runner["SegmentVerdict"]
    format_result_line = runner["format_result_line"]

    with _socket_safe_root(tmp_path, runner) as root:
        service_name = "probe-a-to-b"
        backend_dir = root / f"echo-{service_name}"
        backend_dir.mkdir(mode=0o700)
        sock_blocker = backend_dir / "echo-bridge.sock"
        sock_blocker.mkdir()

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
        assert err.detail == "stage=backend errno=EADDRINUSE"

        verdict = SegmentVerdict("N1b", "FAIL", step=err.step, item=err.item, code=err.code, detail=err.detail)
        line = format_result_line(verdict)
        assert "code=ECHO_BACKEND_UNAVAILABLE" in line
        assert "stage=backend errno=EADDRINUSE" in line
        for forbidden in (str(root), str(backend_dir), str(sock_blocker)):
            assert forbidden not in str(err)
            assert forbidden not in err.detail
            assert forbidden not in line

    long_root = tmp_path / ("long-socket-parent-" + "x" * 95)
    long_root.mkdir()
    server_daemon_long = runner["IsolatedDaemon"](Path(sys.executable), long_root / "shared-a", "dev-a")
    client_daemon_long = runner["IsolatedDaemon"](Path(sys.executable), long_root / "shared-b", "dev-b")
    client_id_long = _identity(1, "owner-b", "ou_b", "d." + "b" * 32)

    with pytest.raises(ScenarioFailure) as long_exc:
        expose(
            long_root,
            server_daemon_long,
            client_daemon_long,
            client_id_long,
            "org-demo",
            "probe-long",
            step="step3-postjoin",
        )

    long_err = long_exc.value
    assert long_err.step == "step3-postjoin"
    assert long_err.item == "probe-long.echo-backend"
    assert long_err.code == "ECHO_BACKEND_UNAVAILABLE"
    assert long_err.detail == "stage=backend errno=none"
    assert str(long_root) not in str(long_err)
    assert str(long_root) not in long_err.detail


def _assert_token_line_inside_runner_function(
    token: str,
    expected_prefix: str,
    expected_call_fragment: str,
    *,
    source_path: Path = RUNNER,
) -> int:
    match = re.fullmatch(re.escape(expected_prefix) + r":([0-9]+)", token)
    assert match is not None, f"unexpected location token: {token!r}"
    lineno = int(match.group(1))
    assert 1 <= lineno <= 999999
    source_lines = source_path.read_text(encoding="utf-8").splitlines()
    assert expected_call_fragment in source_lines[lineno - 1], (
        f"line {lineno} ({source_lines[lineno - 1]!r}) does not contain {expected_call_fragment!r}"
    )
    func_name = expected_prefix.rsplit(".", 1)[-1]
    def_line = next(
        idx
        for idx, text in enumerate(source_lines, start=1)
        if re.match(rf"^\s*def\s+{re.escape(func_name)}\b", text) is not None
    )
    assert lineno > def_line
    return lineno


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
    s1_globals = main_globals["run_s1"].__globals__
    s6_globals = main_globals["run_s6"].__globals__
    probes_globals = runner["expose_and_connect_echo"].__globals__
    topo_globals = s6_globals["capture_home_baseline"].__globals__

    space_id = BOUNDARY_SPACE_ID
    v2_address = _encode_v2_address(space_id)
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
        assert_valid_daemon_request_params(method, params)
        if method == fail_on_method and daemon.name == fail_daemon_name:
            raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(fail_path_fn(daemon)))
        if method == "org.list":
            role = "owner" if daemon.name in ("s1-a1", "shared-a") else "member"
            return {
                "orgs": [{"org": "org-demo", "spaceId": space_id, "role": role}]
                if daemon.name in joined_daemons
                else []
            }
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
            return {"address": v2_address}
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
            exposed_by_service[str(params["name"])] = (remote_port, fwd)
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

    real_unreach = s6_globals["probe_neighbors_unreachable"]

    def fast_unreach(*args: Any, **kwargs: Any) -> dict[str, Any]:
        kwargs["hold_seconds"] = 0.02
        kwargs["poll_interval"] = 0.01
        return real_unreach(*args, **kwargs)

    for seg_globals in (s1_globals, s6_globals):
        monkeypatch.setitem(seg_globals, "IsolatedDaemon", _FakeBoundaryDaemon)
        monkeypatch.setitem(seg_globals, "staging_login_account", fake_login)
        monkeypatch.setitem(seg_globals, "PROBE_WINDOW_SECONDS", 0.05)
        monkeypatch.setitem(seg_globals, "probe_neighbors_unreachable", fast_unreach)
        monkeypatch.setitem(seg_globals, "daemon_request", fake_daemon_request)
    monkeypatch.setitem(s6_globals, "mint_mobe_access_token", lambda _i, acc, **_k: f"tok-bnd-{acc.index}")
    monkeypatch.setitem(s6_globals, "registry_get_default", lambda *_a, **_k: (404, None))
    monkeypatch.setitem(
        s6_globals,
        "assert_cross_account_registry_controls",
        lambda *_a, **_k: {
            "u3DefaultIsolated": True,
            "u3JoinAddressWriteRejected": True,
            "u3MemberRemoveRejected": True,
            "u1GroupAddressIntact": True,
            "u2MembershipIntact": True,
        },
    )
    monkeypatch.setitem(probes_globals, "daemon_request", fake_daemon_request)
    monkeypatch.setitem(topo_globals, "daemon_request", fake_daemon_request)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_configure_tailcat", lambda *_a, **_kw: None)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_read_address", lambda d: (d.root / "home" / "state" / "tailcat" / "address").read_text(encoding="utf-8").strip())
    return forwarders, {"daemons": daemons_by_name}


def test_segment_s6_expose_unexpected_file_not_found_emits_tokens_and_records_evidence(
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
            v_s6, ev_s6 = runner["_run_s6"](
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

        line_s6 = runner["format_result_line"](v_s6)

        assert v_s6.segment == "S6"
        assert v_s6.status == "FAIL"
        assert v_s6.code == "UNEXPECTED_FileNotFoundError"
        assert "code=UNEXPECTED_FileNotFoundError" in line_s6
        tokens = v_s6.detail.split(" ")
        assert len(tokens) == 4
        assert tokens[0] == "errno=ENOENT"
        assert tokens[1] == "role=daemon-socket"
        assert re.fullmatch(
            r"where=_org_network_membership_probes\.expose_and_connect_echo:[0-9]+", tokens[2]
        )
        assert tokens[3].startswith("at=")
        _assert_token_line_inside_runner_function(
            tokens[3].removeprefix("at="),
            "_org_network_membership_segments_registry.run_s6",
            "expose_and_connect_echo",
            source_path=SEG_REG,
        )
        assert v_s6.detail in line_s6
        assert ev_s6["detail"] == v_s6.detail
        assert ev_s6["verdict"] == "FAIL"
        assert "leavePreconditionsMet" not in ev_s6
        assert str(root) not in line_s6
        assert str(root) not in json.dumps(ev_s6)


def test_segment_s1_unexpected_file_not_found_emits_tokens_and_records_evidence(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")
    root = tmp_path / "s1-run-root"
    root.mkdir()
    forwarders, _state = _build_boundary_harness(
        runner,
        monkeypatch,
        tmp_path,
        fail_on_method="org.address",
        fail_daemon_name="s1-a1",
        fail_path_fn=lambda d: d.root / "home" / "tailnet" / "membership.json",
    )
    try:
        v_s1, ev_s1 = runner["_run_s1"](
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

    line_s1 = runner["format_result_line"](v_s1)
    assert v_s1.segment == "S1"
    assert v_s1.status == "FAIL"
    assert v_s1.code == "UNEXPECTED_FileNotFoundError"
    assert "code=UNEXPECTED_FileNotFoundError" in line_s1
    tokens = v_s1.detail.split(" ")
    assert len(tokens) == 4
    assert tokens[0] == "errno=ENOENT"
    assert tokens[1] == "role=membership-store"
    assert re.fullmatch(
        r"where=_org_network_membership_probes\.create_accepting_root_org:[0-9]+", tokens[2]
    )
    assert tokens[3].startswith("at=")
    _assert_token_line_inside_runner_function(
        tokens[3].removeprefix("at="),
        "_org_network_membership_segments_core.run_s1",
        "create_accepting_root_org",
        source_path=SEG_CORE,
    )
    assert v_s1.detail in line_s1
    assert ev_s1["detail"] == v_s1.detail
    assert str(root) not in line_s1
    assert str(root) not in json.dumps(ev_s1)


def test_segment_s6_leave_unexpected_file_not_found_emits_tokens_and_records_evidence(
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
            v_s6, ev_s6 = runner["_run_s6"](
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

        line_s6 = runner["format_result_line"](v_s6)
        assert ev_s6["postJoinTcpBidirectional"] is True
        assert ev_s6["leavePreconditionsMet"] is True
        assert v_s6.segment == "S6"
        assert v_s6.status == "FAIL"
        assert v_s6.code == "UNEXPECTED_FileNotFoundError"
        assert "code=UNEXPECTED_FileNotFoundError" in line_s6
        tokens = v_s6.detail.split(" ")
        assert len(tokens) == 4
        assert tokens[0] == "errno=ENOENT"
        assert tokens[1] == "role=daemon-socket"
        assert re.fullmatch(
            r"where=_org_network_membership_probes\.leave_preview_and_confirm:[0-9]+", tokens[2]
        )
        assert tokens[3].startswith("at=")
        _assert_token_line_inside_runner_function(
            tokens[3].removeprefix("at="),
            "_org_network_membership_segments_registry.run_s6",
            "leave_preview_and_confirm",
            source_path=SEG_REG,
        )
        assert v_s6.detail in line_s6
        assert ev_s6["detail"] == v_s6.detail
        assert str(root) not in line_s6
        assert str(root) not in json.dumps(ev_s6)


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
    assert len(lines) == 10
    for seg, line in zip(("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10"), lines, strict=True):
        assert line.startswith(f"RESULT {seg} FAIL ")

    evidence_obj = json.loads(next(artifacts.glob("e2e-034-evidence-*.json")).read_text(encoding="utf-8"))
    detail = evidence_obj["detail"]
    tokens = detail.split(" ")
    assert len(tokens) == 4
    assert tokens[0] == "errno=ENOENT"
    assert tokens[1] == "role=sidecar-binary"
    assert tokens[2].startswith("where=")
    _assert_token_line_inside_runner_function(
        tokens[2].removeprefix("where="),
        "run-org-network-membership.main.<locals>._run_bounded",
        "_execute_staging",
    )
    assert tokens[3].startswith("at=")
    _assert_token_line_inside_runner_function(
        tokens[3].removeprefix("at="),
        "run-org-network-membership.main",
        "_with_deadline",
    )
    for line in lines:
        assert "code=UNEXPECTED_FileNotFoundError" in line
        assert line.endswith(detail)
        for token in line.split(" "):
            assert PUBLIC_TOKEN_RE.fullmatch(token) is not None, f"non-public token: {token!r}"
        assert str(tmp_path) not in line
        assert sidecar_path not in line
        assert "tester-1" not in line
        assert "sentinel-pass-zero-999" not in line

    assert str(tmp_path) not in json.dumps(evidence_obj)


@pytest.mark.parametrize(
    ("diagnostics", "expected", "status"),
    [
        ({"registryReason": "creator-mismatch", "registryHttpStatus": 200}, "creator-mismatch", "200"),
        ({"registryReason": "timeout"}, "timeout", None),
        ({"registryReason": "secret-token", "registryHttpStatus": True}, "[redacted]", "[redacted]"),
    ],
)
def test_staging_registry_failure_details_are_filtered(runner, tmp_path, diagnostics, expected, status):
    from tests.integration.e2e.harness.diagnostics.test_e2e034_login_reason import (
        _profile,
        _staging_account,
        _write_fake_mobe,
    )

    payload = {"ok": False, "code": "ORG_REGISTRY_UNAVAILABLE", "data": {"failure": {
        "code": "ORG_REGISTRY_UNAVAILABLE", **diagnostics,
    }}}
    executable = _write_fake_mobe(tmp_path, stdout_text=json.dumps(payload), exit_code=1, emit_challenge=False)
    daemon = runner["IsolatedDaemon"](executable, tmp_path / "registry", "s2", listen="tcp/127.0.0.1:49006")
    with pytest.raises(runner["ScenarioFailure"]) as failure:
        runner["staging_login_account"](
            daemon, _profile(), "/opt/mobe-tailcat", _staging_account(runner, 0),
            checked_result_fn=runner["checked_result"], approve_fn=lambda *_a, **_kw: None,
        )
    tokens = failure.value.detail.split()
    assert f"registry-reason={expected}" in tokens
    assert [token for token in tokens if token.startswith("registry-http-status=")] == (
        [] if status is None else [f"registry-http-status={status}"]
    )
    assert "secret-token" not in failure.value.detail
