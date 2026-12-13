# Decision record:
# - Covers P2 BetterAuth mailbox Python sidecar stdio injection adapter:
#   derive_client_key, mailbox_seal, mailbox_open, create_bound_invite across
#   controller, actor authority, supervisor, and SidecarMailboxAdapter.
# - Exercises requestId correlation, monotonic timeouts, stale late-reply
#   discard, cancellation, secret redaction, and real Go mobe-tailcat stdio
#   interoperability.
"""Tests for the P2 sidecar mailbox stdio adapter and controller/supervisor wiring."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from mobe.core.edge.services.forwarding import (
    ForwardingControllerAuthority,
    ForwardingSidecarController,
    ForwardingSidecarError,
    ForwardingSidecarSupervisor,
    SidecarMailboxAdapter,
)
from mobe.core.edge.services.forwarding.mailbox import (
    MAILBOX_CANCELLED,
    MAILBOX_TIMEOUT,
)
from mobe.core.edge.services.forwarding.policy import FORWARD_PROTOCOL_VERSION
from mobe.kernel import GenerationScheduler

AUTH_PUB = "nodekey:" + "a1" * 32
OTHER_PUB = "nodekey:" + "b2" * 32
DEV_PUB = "nodekey:" + "c3" * 32
ZERO_PUB = "nodekey:" + "00" * 32
VALID_CT = base64.urlsafe_b64encode(b"X" * 64).decode("ascii").rstrip("=")
SECRET_PAYLOAD = "mobe-invite:v3:SECRET_INVITE_MARKER_tcFakePsk0123456789abcdef"


def _write_fake_mailbox_sidecar(path: Path) -> None:
    script = """
import json, sys, time

def emit(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\\n")
    sys.stdout.flush()

emit({
    "v": 8,
    "event": "hello",
    "sidecar": "fake-mailbox",
    "tailcat": "test",
    "capabilities": [
        "tailnet-membership-v1",
        "tailnet-control-v2",
        "unix-inbound-v1",
        "forwarding-request-id-v1",
        "client-key-derivation-v1",
    ],
})

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    cmd = json.loads(line)
    op = cmd.get("op")
    req_id = cmd.get("requestId")
    if op == "up":
        emit({
            "v": 8,
            "event": "state",
            "state": "Running",
            "requestId": req_id,
            "serverPublic": "nodekey:" + "a1" * 32,
            "clientPublic": "nodekey:" + "d4" * 32,
            "peers": [],
            "readiness": {"sidecar": True, "control": True, "member": True},
        })
    elif op == "down":
        emit({"v": 8, "event": "exited"})
        break
    elif op == "derive-client-key":
        srv = cmd["serverPublic"]
        if srv == "nodekey:" + "99" * 32:
            time.sleep(0.35)
        emit({
            "v": 8,
            "event": "client-key-derived",
            "requestId": req_id,
            "serverPublic": srv,
            "clientPublic": "nodekey:" + "c3" * 32,
        })
    elif op == "mailbox-seal":
        binding = cmd["binding"]
        if binding["org"] == "slow-org":
            time.sleep(0.35)
        if binding["org"] == "err-org":
            emit({
                "v": 8,
                "event": "error",
                "requestId": req_id,
                "code": "BAD_REQUEST",
                "message": "bad " + cmd["payload"],
            })
            continue
        if binding["org"] == "bad-reply-org":
            emit({
                "v": 8,
                "event": "mailbox-sealed",
                "requestId": req_id,
                "authorityServerPublic": "nodekey:" + "a1" * 32,
                "ciphertext": "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo0NTY3ODkwMTIzNDU2Nzg5MA",
                "payload": "leak",
            })
            continue
        emit({
            "v": 8,
            "event": "mailbox-sealed",
            "requestId": req_id,
            "authorityServerPublic": "nodekey:" + "a1" * 32,
            "ciphertext": "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo0NTY3ODkwMTIzNDU2Nzg5MA",
        })
    elif op == "mailbox-open":
        binding = cmd["binding"]
        if binding["org"] == "slow-org":
            time.sleep(0.35)
        if binding["org"] == "expired-org":
            emit({
                "v": 8,
                "event": "error",
                "requestId": req_id,
                "code": "MAILBOX_BOX_EXPIRED",
                "message": "expired " + cmd["ciphertext"],
            })
            continue
        if binding["org"] == "invalid-org":
            emit({
                "v": 8,
                "event": "error",
                "requestId": req_id,
                "code": "MAILBOX_BOX_INVALID",
                "message": "invalid " + cmd["ciphertext"],
            })
            continue
        if binding["org"] == "bad-reply-org":
            emit({
                "v": 8,
                "event": "mailbox-opened",
                "requestId": req_id,
                "expiresAtMs": 0,
                "payload": "ok",
            })
            continue
        emit({
            "v": 8,
            "event": "mailbox-opened",
            "requestId": req_id,
            "expiresAtMs": 1793076000000,
            "payload": "opened-payload-" + binding["org"],
        })
    elif op == "invite-create":
        params = cmd["params"]
        if params.get("boundOwner") == "conflict-sub":
            emit({
                "v": 8,
                "event": "error",
                "requestId": req_id,
                "op": "invite-create",
                "code": "OPERATION_CONFLICT",
                "message": "conflict",
            })
            continue
        emit({
            "v": 8,
            "event": "membership-result",
            "requestId": req_id,
            "op": "invite-create",
            "data": {
                "invite": {
                    "version": 3,
                    "tailnetId": params["tailnetId"],
                    "authority": {
                        "owner": "u.alice",
                        "deviceId": "alice-dev",
                        "masterPublic": "nodekey:" + "d4" * 32,
                        "serverPublic": "nodekey:" + "a1" * 32,
                        "address": "tcPlaceholderAddressNotASecret",
                        "controlPort": 7448,
                    },
                    "inviteId": "inv-" + params["operationId"],
                    "token": "tok-" + params["boundOwner"],
                    "expiresAtMs": params["expiresAtMs"],
                }
            },
        })
"""
    path.write_text(script.strip() + "\n", encoding="utf-8")


def _make_up(tmp_path: Path, *, owner: str = "u.bob", device: str = "dev-1") -> dict[str, Any]:
    return {
        "v": FORWARD_PROTOCOL_VERSION,
        "op": "up",
        "keyFile": str(tmp_path / "device.key"),
        "addressFile": str(tmp_path / "device.addr"),
        "membershipStore": str(tmp_path / "membership.json"),
        "owner": owner,
        "deviceId": device,
        "inboundTarget": "tcp:127.0.0.1:7443",
    }


def _start_controller(tmp_path: Path, script: Path, *, timeout: float = 5.0) -> ForwardingSidecarController:
    return ForwardingSidecarController(
        [sys.executable, "-u", str(script)],
        _make_up(tmp_path),
        timeout=timeout,
    )


def test_mailbox_adapter_controller_roundtrip_and_bound_invite(tmp_path: Path) -> None:
    script = tmp_path / "fake_sidecar.py"
    _write_fake_mailbox_sidecar(script)
    controller = _start_controller(tmp_path, script)
    try:
        adapter = SidecarMailboxAdapter.from_controller(controller)
        assert adapter.derive_client_key(AUTH_PUB) == DEV_PUB

        sealed = adapter.mailbox_seal(
            binding={
                "requestId": "req-1",
                "mailboxId": "mb-1",
                "org": "acme",
                "uid": "sub-oidc-9876",
                "owner": "bob",
                "devicePublicKey": DEV_PUB,
                "expiresAtMs": 1793076000000,
            },
            payload=SECRET_PAYLOAD,
        )
        assert sealed == {
            "authorityServerPublic": AUTH_PUB,
            "ciphertext": "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo0NTY3ODkwMTIzNDU2Nzg5MA",
        }

        opened = adapter.mailbox_open(
            authority_server_public=AUTH_PUB,
            binding={
                "requestId": "req-1",
                "mailboxId": "mb-1",
                "org": "acme",
                "uid": "sub-oidc-9876",
            },
            ciphertext=sealed["ciphertext"],
        )
        assert opened == {"expiresAtMs": 1793076000000, "payload": "opened-payload-acme"}

        created = adapter.create_bound_invite(
            operation_id="op-bind-1",
            tailnet_id="tn-root",
            space_id="sp-sub",
            expires_at_ms=1793076000000,
            bound_owner="bob",
            bound_subject="sub-oidc-9876",
            bound_client_public=DEV_PUB,
        )
        assert created["invite"]["version"] == 3
        assert created["invite"]["inviteId"] == "inv-op-bind-1"
    finally:
        controller.close()


def test_mailbox_validation_redaction_and_error_codes(tmp_path: Path) -> None:
    script = tmp_path / "fake_sidecar.py"
    _write_fake_mailbox_sidecar(script)
    controller = _start_controller(tmp_path, script)
    try:
        adapter = SidecarMailboxAdapter.from_controller(controller)

        with pytest.raises(ForwardingSidecarError) as exc:
            adapter.mailbox_seal(
                binding={
                    "requestId": "req-1",
                    "mailboxId": "mb-1",
                    "org": "acme",
                    "uid": "user:sub-1",
                    "owner": "bob",
                    "devicePublicKey": DEV_PUB,
                    "expiresAtMs": 1793076000000,
                },
                payload=SECRET_PAYLOAD,
            )
        assert exc.value.code == "BAD_REQUEST"
        assert SECRET_PAYLOAD not in str(exc.value)

        with pytest.raises(ForwardingSidecarError) as exc:
            adapter.mailbox_seal(
                binding={
                    "requestId": "req-1",
                    "mailboxId": "mb-1",
                    "org": "acme",
                    "uid": "sub-1",
                    "owner": "bob",
                    "devicePublicKey": ZERO_PUB,
                    "expiresAtMs": 1793076000000,
                },
                payload=SECRET_PAYLOAD,
            )
        assert exc.value.code == "BAD_REQUEST"

        with pytest.raises(ForwardingSidecarError) as exc:
            adapter.mailbox_seal(
                binding={
                    "requestId": "req-1",
                    "mailboxId": "mb-1",
                    "org": "err-org",
                    "uid": "sub-1",
                    "owner": "bob",
                    "devicePublicKey": DEV_PUB,
                    "expiresAtMs": 1793076000000,
                },
                payload=SECRET_PAYLOAD,
            )
        assert exc.value.code == "BAD_REQUEST"
        assert SECRET_PAYLOAD not in str(exc.value)
        assert "SECRET_INVITE_MARKER" not in str(exc.value)

        with pytest.raises(ForwardingSidecarError) as exc:
            adapter.mailbox_seal(
                binding={
                    "requestId": "req-1",
                    "mailboxId": "mb-1",
                    "org": "bad-reply-org",
                    "uid": "sub-1",
                    "owner": "bob",
                    "devicePublicKey": DEV_PUB,
                    "expiresAtMs": 1793076000000,
                },
                payload=SECRET_PAYLOAD,
            )
        assert exc.value.code == "BAD_REQUEST"

        with pytest.raises(ForwardingSidecarError) as exc:
            adapter.mailbox_open(
                authority_server_public=AUTH_PUB,
                binding={"requestId": "req-1", "mailboxId": "mb-1", "org": "expired-org", "uid": "u.bob"},
                ciphertext=VALID_CT,
            )
        assert exc.value.code == "MAILBOX_BOX_EXPIRED"
        assert VALID_CT not in str(exc.value)

        with pytest.raises(ForwardingSidecarError) as exc:
            adapter.mailbox_open(
                authority_server_public=AUTH_PUB,
                binding={"requestId": "req-1", "mailboxId": "mb-1", "org": "invalid-org", "uid": "u.bob"},
                ciphertext=VALID_CT,
            )
        assert exc.value.code == "MAILBOX_BOX_INVALID"
        assert VALID_CT not in str(exc.value)

        with pytest.raises(ForwardingSidecarError) as exc:
            adapter.mailbox_open(
                authority_server_public=AUTH_PUB,
                binding={"requestId": "req-1", "mailboxId": "mb-1", "org": "bad-reply-org", "uid": "u.bob"},
                ciphertext=VALID_CT,
            )
        assert exc.value.code == "BAD_REQUEST"

        with pytest.raises(ForwardingSidecarError) as exc:
            adapter.mailbox_open(
                authority_server_public=AUTH_PUB,
                binding={"requestId": "req-1", "mailboxId": "mb-1", "org": "acme", "uid": "u.bob"},
                ciphertext=VALID_CT + "=",
            )
        assert exc.value.code == "BAD_REQUEST"

        with pytest.raises(ForwardingSidecarError) as exc:
            adapter.create_bound_invite(
                operation_id="op-bad",
                tailnet_id="tn-root",
                space_id="tn-root",
                expires_at_ms=1793076000000,
                bound_owner="bob",
                bound_subject="user:sub-1",
                bound_client_public=DEV_PUB,
            )
        assert exc.value.code == "BAD_REQUEST"

        with pytest.raises(ForwardingSidecarError) as exc:
            adapter.create_bound_invite(
                operation_id="op-utf8-over",
                tailnet_id="tn-root",
                space_id="tn-root",
                expires_at_ms=1793076000000,
                bound_owner="张" * 342,
                bound_subject="sub-1",
                bound_client_public=DEV_PUB,
            )
        assert exc.value.code == "BAD_REQUEST"

        with pytest.raises(ForwardingSidecarError) as exc:
            adapter.mailbox_seal(
                binding={
                    "requestId": "req-sur",
                    "mailboxId": "mb-1",
                    "org": "acme",
                    "uid": "sub-1",
                    "owner": "bad\ud800owner",
                    "devicePublicKey": DEV_PUB,
                    "expiresAtMs": 1793076000000,
                },
                payload=SECRET_PAYLOAD,
            )
        assert exc.value.code == "BAD_REQUEST"

        with pytest.raises(ForwardingSidecarError) as exc:
            adapter.create_bound_invite(
                operation_id="op-cf",
                tailnet_id="tn-root",
                space_id="tn-root",
                expires_at_ms=1793076000000,
                bound_owner="conflict-sub",
                bound_subject="sub-1",
                bound_client_public=DEV_PUB,
            )
        assert exc.value.code == "OPERATION_CONFLICT"
    finally:
        controller.close()


def test_mailbox_timeout_cancellation_and_stale_discard(tmp_path: Path) -> None:
    script = tmp_path / "fake_sidecar.py"
    _write_fake_mailbox_sidecar(script)
    controller = _start_controller(tmp_path, script)
    try:
        adapter = SidecarMailboxAdapter.from_controller(controller)

        pre_cancel = threading.Event()
        pre_cancel.set()
        with pytest.raises(ForwardingSidecarError) as exc:
            adapter.mailbox_seal(
                binding={
                    "requestId": "req-c",
                    "mailboxId": "mb-c",
                    "org": "acme",
                    "uid": "sub-1",
                    "owner": "bob",
                    "devicePublicKey": DEV_PUB,
                    "expiresAtMs": 1793076000000,
                },
                payload=SECRET_PAYLOAD,
                cancel=pre_cancel,
            )
        assert exc.value.code == MAILBOX_CANCELLED

        with pytest.raises(ForwardingSidecarError) as exc:
            adapter.create_bound_invite(
                operation_id="op-cancel",
                tailnet_id="tn-root",
                space_id="tn-root",
                expires_at_ms=1793076000000,
                bound_owner="bob",
                bound_subject="sub-1",
                bound_client_public=DEV_PUB,
                cancel=pre_cancel,
            )
        assert exc.value.code == MAILBOX_CANCELLED

        with pytest.raises(ForwardingSidecarError) as exc:
            adapter.mailbox_open(
                authority_server_public=AUTH_PUB,
                binding={"requestId": "req-t", "mailboxId": "mb-t", "org": "slow-org", "uid": "u.bob"},
                ciphertext=VALID_CT,
                timeout=0.05,
            )
        assert exc.value.code == MAILBOX_TIMEOUT

        mid_cancel = threading.Event()
        timer = threading.Timer(0.05, mid_cancel.set)
        timer.start()
        try:
            with pytest.raises(ForwardingSidecarError) as exc:
                adapter.derive_client_key("nodekey:" + "99" * 32, timeout=2.0, cancel=mid_cancel)
            assert exc.value.code == MAILBOX_CANCELLED
        finally:
            timer.cancel()

        time.sleep(0.45)
        fresh = adapter.mailbox_open(
            authority_server_public=AUTH_PUB,
            binding={"requestId": "req-fresh", "mailboxId": "mb-fresh", "org": "fresh-org", "uid": "u.bob"},
            ciphertext=VALID_CT,
            timeout=2.0,
        )
        assert fresh["payload"] == "opened-payload-fresh-org"
    finally:
        controller.close()


def test_mailbox_adapter_through_actor_authority_and_supervisor(tmp_path: Path, actor_host: Any) -> None:
    script = tmp_path / "fake_sidecar.py"
    _write_fake_mailbox_sidecar(script)
    scheduler = GenerationScheduler()
    try:
        supervisor = ForwardingSidecarSupervisor(
            {},
            event_log=lambda *_args, **_kw: None,
            controller_factory=lambda _env, on_exit: ForwardingSidecarController(
                [sys.executable, "-u", str(script)],
                _make_up(tmp_path),
                on_exit=on_exit,
            ),
            scheduler=scheduler,
            actor_host=actor_host,
            own_io=True,
        )
        adapter = SidecarMailboxAdapter.from_supervisor(supervisor)
        with pytest.raises(ForwardingSidecarError) as exc:
            adapter.mailbox_seal(
                binding={
                    "requestId": "req-1",
                    "mailboxId": "mb-1",
                    "org": "acme",
                    "uid": "sub-1",
                    "owner": "bob",
                    "devicePublicKey": DEV_PUB,
                    "expiresAtMs": 1793076000000,
                },
                payload=SECRET_PAYLOAD,
            )
        assert exc.value.code == "AUTHORITY_UNREACHABLE"
        assert SECRET_PAYLOAD not in str(exc.value)

        supervisor.ensure_started()
        try:
            assert isinstance(supervisor.endpoints().controller, ForwardingControllerAuthority)
            assert adapter.derive_client_key(AUTH_PUB) == DEV_PUB
            sealed = adapter.mailbox_seal(
                binding={
                    "requestId": "req-s1",
                    "mailboxId": "mb-s1",
                    "org": "acme",
                    "uid": "sub-1",
                    "owner": "bob",
                    "devicePublicKey": DEV_PUB,
                    "expiresAtMs": 1793076000000,
                },
                payload=SECRET_PAYLOAD,
            )
            assert sealed["authorityServerPublic"] == AUTH_PUB
            opened = adapter.mailbox_open(
                authority_server_public=AUTH_PUB,
                binding={"requestId": "req-s1", "mailboxId": "mb-s1", "org": "acme", "uid": "sub-1"},
                ciphertext=sealed["ciphertext"],
            )
            assert opened["payload"] == "opened-payload-acme"
            created = adapter.create_bound_invite(
                operation_id="op-sup-1",
                tailnet_id="tn-root",
                space_id="tn-root",
                expires_at_ms=1793076000000,
                bound_owner="bob",
                bound_subject="sub-1",
                bound_client_public=DEV_PUB,
            )
            assert created["invite"]["inviteId"] == "inv-op-sup-1"
        finally:
            supervisor.close()
    finally:
        scheduler.shutdown()


def _resolve_go_binary() -> str | None:
    explicit = os.environ.get("MOBE_GO", "").strip()
    if explicit:
        path = Path(explicit).expanduser()
        assert path.is_file(), f"MOBE_GO does not point to a file: {path}"
        return str(path)
    return shutil.which("go")


def test_mailbox_adapter_real_go_sidecar_stdio_interop(tmp_path: Path) -> None:
    go_bin = _resolve_go_binary()
    sidecar_dir = Path(__file__).resolve().parents[4] / "sidecar" / "mobe-tailcat"
    if not go_bin or not sidecar_dir.exists():
        pytest.skip("Go toolchain (MOBE_GO or go on PATH) or sidecar source not available")
    binary = tmp_path / "mobe-tailcat"
    relay_bin = tmp_path / "mobe-tailcat-labrelay"
    env = dict(os.environ)
    env.setdefault("GOFLAGS", "-mod=readonly")
    subprocess.run(
        [go_bin, "build", "-o", str(binary), "./cmd/mobe-tailcat"],
        cwd=str(sidecar_dir),
        env=env,
        check=True,
    )
    subprocess.run(
        [go_bin, "build", "-o", str(relay_bin), "./cmd/mobe-tailcat-labrelay"],
        cwd=str(sidecar_dir),
        env=env,
        check=True,
    )

    auth_dir = tmp_path / "auth"
    bob_dir = tmp_path / "bob"
    utf8_dir = tmp_path / "utf8"
    auth_dir.mkdir(mode=0o700)
    bob_dir.mkdir(mode=0o700)
    utf8_dir.mkdir(mode=0o700)
    auth_key = auth_dir / "dev.key"
    bob_key = bob_dir / "dev.key"
    utf8_key = utf8_dir / "dev.key"
    subprocess.run([str(binary), "genkey", "--out", str(auth_key)], check=True, capture_output=True)
    subprocess.run([str(binary), "genkey", "--out", str(bob_key)], check=True, capture_output=True)
    subprocess.run([str(binary), "genkey", "--out", str(utf8_key)], check=True, capture_output=True)

    utf8_owner = "user:张伟 · José 🚀"
    utf8_owner_stripped = "张伟 · José 🚀"
    utf8_owner_nfd = "user:张伟 · Jose\u0301 🚀"
    utf8_owner_lower = "user:张伟 · josé 🚀"
    utf8_owner_padded = utf8_owner + " "

    relay_proc = subprocess.Popen(
        [str(relay_bin)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert relay_proc.stdout is not None
        relay_cfg = json.loads(relay_proc.stdout.readline())["derp"]
        derp = {
            "host": relay_cfg["host"],
            "derpPort": relay_cfg["derpPort"],
            "stunPort": relay_cfg["stunPort"],
            "insecureForTests": True,
        }
        auth_ctrl = ForwardingSidecarController(
            [str(binary), "forward"],
            {
                "v": FORWARD_PROTOCOL_VERSION,
                "op": "up",
                "keyFile": str(auth_key),
                "addressFile": str(auth_dir / "dev.addr"),
                "membershipStore": str(auth_dir / "membership.json"),
                "owner": "alice",
                "deviceId": "alice-dev",
                "inboundTarget": "tcp:127.0.0.1:1",
                "controlPort": 7448,
                "derp": derp,
            },
            timeout=15.0,
        )
        bob_ctrl = ForwardingSidecarController(
            [str(binary), "forward"],
            {
                "v": FORWARD_PROTOCOL_VERSION,
                "op": "up",
                "keyFile": str(bob_key),
                "addressFile": str(bob_dir / "dev.addr"),
                "membershipStore": str(bob_dir / "membership.json"),
                "owner": "bob",
                "deviceId": "bob-dev",
                "inboundTarget": "tcp:127.0.0.1:1",
                "controlPort": 7449,
                "derp": derp,
            },
            timeout=15.0,
        )
        utf8_ctrl = ForwardingSidecarController(
            [str(binary), "forward"],
            {
                "v": FORWARD_PROTOCOL_VERSION,
                "op": "up",
                "keyFile": str(utf8_key),
                "addressFile": str(utf8_dir / "dev.addr"),
                "membershipStore": str(utf8_dir / "membership.json"),
                "owner": utf8_owner,
                "deviceId": "utf8-dev",
                "inboundTarget": "tcp:127.0.0.1:1",
                "controlPort": 7450,
                "derp": derp,
            },
            timeout=15.0,
        )
        try:
            auth_adapter = SidecarMailboxAdapter.from_controller(auth_ctrl)
            bob_adapter = SidecarMailboxAdapter.from_controller(bob_ctrl)
            utf8_adapter = SidecarMailboxAdapter.from_controller(utf8_ctrl)

            device_pub = bob_adapter.derive_client_key(auth_ctrl.server_public)
            assert device_pub.startswith("nodekey:")
            utf8_device_pub = utf8_adapter.derive_client_key(auth_ctrl.server_public)
            assert utf8_device_pub.startswith("nodekey:")

            auth_addr = (auth_dir / "dev.addr").read_text(encoding="utf-8").strip()
            auth_ctrl.membership_request(
                "membership-init",
                {
                    "operationId": "op-init-real",
                    "tailnetId": "tn-real",
                    "authority": {
                        "owner": "alice",
                        "deviceId": "alice-dev",
                        "masterPublic": auth_ctrl.client_public,
                        "serverPublic": auth_ctrl.server_public,
                        "address": auth_addr,
                        "controlPort": 7448,
                    },
                    "migration": {"source": "new", "sourceDigest": "", "completed": True},
                    "members": [
                        {
                            "owner": "alice",
                            "deviceId": "alice-dev",
                            "masterPublic": auth_ctrl.client_public,
                            "serverPublic": auth_ctrl.server_public,
                            "clientPublicByServer": {},
                            "address": auth_addr,
                            "state": "active",
                            "revision": 1,
                        }
                    ],
                },
            )
            verified_sub = "sub-oidc-9876"
            expiry = int(time.time() * 1000) + 1_200_000
            created = auth_adapter.create_bound_invite(
                operation_id="op-bound-real",
                tailnet_id="tn-real",
                space_id="tn-real",
                expires_at_ms=expiry,
                bound_owner="bob",
                bound_subject=verified_sub,
                bound_client_public=device_pub,
            )
            assert created["invite"]["version"] == 3

            utf8_sub = "sub-oidc-utf8-42"
            utf8_created = auth_adapter.create_bound_invite(
                operation_id="op-bound-utf8",
                tailnet_id="tn-real",
                space_id="tn-real",
                expires_at_ms=expiry,
                bound_owner=utf8_owner,
                bound_subject=utf8_sub,
                bound_client_public=utf8_device_pub,
            )
            assert utf8_created["invite"]["version"] == 3
            utf8_replayed = auth_adapter.create_bound_invite(
                operation_id="op-bound-utf8",
                tailnet_id="tn-real",
                space_id="tn-real",
                expires_at_ms=expiry,
                bound_owner=utf8_owner,
                bound_subject=utf8_sub,
                bound_client_public=utf8_device_pub,
            )
            assert utf8_replayed == utf8_created
            for variant_owner in (utf8_owner_stripped, utf8_owner_nfd, utf8_owner_lower, utf8_owner_padded):
                with pytest.raises(ForwardingSidecarError) as exc_utf8_cf:
                    auth_adapter.create_bound_invite(
                        operation_id="op-bound-utf8",
                        tailnet_id="tn-real",
                        space_id="tn-real",
                        expires_at_ms=expiry,
                        bound_owner=variant_owner,
                        bound_subject=utf8_sub,
                        bound_client_public=utf8_device_pub,
                    )
                assert exc_utf8_cf.value.code == "OPERATION_CONFLICT"

            with pytest.raises(ForwardingSidecarError) as exc_sub_cf:
                auth_adapter.create_bound_invite(
                    operation_id="op-bound-real",
                    tailnet_id="tn-real",
                    space_id="tn-real",
                    expires_at_ms=expiry,
                    bound_owner="bob",
                    bound_subject="sub-other-1111",
                    bound_client_public=device_pub,
                )
            assert exc_sub_cf.value.code == "OPERATION_CONFLICT"

            real_secret = "mobe-invite:v3:REAL_INTEROP_SECRET_" + auth_addr
            sealed = auth_adapter.mailbox_seal(
                binding={
                    "requestId": "req-real-1",
                    "mailboxId": "mb-real-1",
                    "org": "acme",
                    "uid": verified_sub,
                    "owner": "bob",
                    "devicePublicKey": device_pub,
                    "expiresAtMs": expiry,
                },
                payload=real_secret,
            )
            assert sealed["authorityServerPublic"] == auth_ctrl.server_public
            assert real_secret not in sealed["ciphertext"]

            opened = bob_adapter.mailbox_open(
                authority_server_public=auth_ctrl.server_public,
                binding={
                    "requestId": "req-real-1",
                    "mailboxId": "mb-real-1",
                    "org": "acme",
                    "uid": verified_sub,
                },
                ciphertext=sealed["ciphertext"],
            )
            assert opened == {"expiresAtMs": expiry, "payload": real_secret}

            utf8_sealed = auth_adapter.mailbox_seal(
                binding={
                    "requestId": "req-utf8-1",
                    "mailboxId": "mb-utf8-1",
                    "org": "acme",
                    "uid": utf8_sub,
                    "owner": utf8_owner,
                    "devicePublicKey": utf8_device_pub,
                    "expiresAtMs": expiry,
                },
                payload=real_secret,
            )
            utf8_opened = utf8_adapter.mailbox_open(
                authority_server_public=auth_ctrl.server_public,
                binding={
                    "requestId": "req-utf8-1",
                    "mailboxId": "mb-utf8-1",
                    "org": "acme",
                    "uid": utf8_sub,
                },
                ciphertext=utf8_sealed["ciphertext"],
            )
            assert utf8_opened == {"expiresAtMs": expiry, "payload": real_secret}

            for idx, wrong_utf8 in enumerate((utf8_owner_stripped, utf8_owner_nfd, utf8_owner_lower, utf8_owner_padded)):
                sealed_mismatch = auth_adapter.mailbox_seal(
                    binding={
                        "requestId": f"req-utf8-m-{idx}",
                        "mailboxId": "mb-utf8-1",
                        "org": "acme",
                        "uid": utf8_sub,
                        "owner": wrong_utf8,
                        "devicePublicKey": utf8_device_pub,
                        "expiresAtMs": expiry,
                    },
                    payload=real_secret,
                )
                with pytest.raises(ForwardingSidecarError) as exc_utf8_open:
                    utf8_adapter.mailbox_open(
                        authority_server_public=auth_ctrl.server_public,
                        binding={
                            "requestId": f"req-utf8-m-{idx}",
                            "mailboxId": "mb-utf8-1",
                            "org": "acme",
                            "uid": utf8_sub,
                        },
                        ciphertext=sealed_mismatch["ciphertext"],
                    )
                assert exc_utf8_open.value.code == "MAILBOX_BOX_INVALID"

            with pytest.raises(ForwardingSidecarError) as exc_owner_uid:
                bob_adapter.mailbox_open(
                    authority_server_public=auth_ctrl.server_public,
                    binding={
                        "requestId": "req-real-1",
                        "mailboxId": "mb-real-1",
                        "org": "acme",
                        "uid": "bob",
                    },
                    ciphertext=sealed["ciphertext"],
                )
            assert exc_owner_uid.value.code == "MAILBOX_BOX_INVALID"

            sealed_wrong_owner = auth_adapter.mailbox_seal(
                binding={
                    "requestId": "req-real-2",
                    "mailboxId": "mb-real-1",
                    "org": "acme",
                    "uid": verified_sub,
                    "owner": "carol",
                    "devicePublicKey": device_pub,
                    "expiresAtMs": expiry,
                },
                payload=real_secret,
            )
            with pytest.raises(ForwardingSidecarError) as exc_jwt_owner:
                bob_adapter.mailbox_open(
                    authority_server_public=auth_ctrl.server_public,
                    binding={
                        "requestId": "req-real-2",
                        "mailboxId": "mb-real-1",
                        "org": "acme",
                        "uid": verified_sub,
                    },
                    ciphertext=sealed_wrong_owner["ciphertext"],
                )
            assert exc_jwt_owner.value.code == "MAILBOX_BOX_INVALID"

            with pytest.raises(ForwardingSidecarError) as exc:
                bob_adapter.mailbox_open(
                    authority_server_public=OTHER_PUB,
                    binding={
                        "requestId": "req-real-1",
                        "mailboxId": "mb-real-1",
                        "org": "acme",
                        "uid": verified_sub,
                    },
                    ciphertext=sealed["ciphertext"],
                )
            assert exc.value.code == "MAILBOX_BOX_INVALID"
            assert real_secret not in str(exc.value)
            assert sealed["ciphertext"] not in str(exc.value)

            for tail in (auth_ctrl.stderr_tail, bob_ctrl.stderr_tail, utf8_ctrl.stderr_tail):
                joined = "\n".join(tail)
                assert real_secret not in joined
                assert auth_addr not in joined
                assert sealed["ciphertext"] not in joined
                assert utf8_sealed["ciphertext"] not in joined
        finally:
            utf8_ctrl.close()
            bob_ctrl.close()
            auth_ctrl.close()
    finally:
        if relay_proc.stdin is not None:
            relay_proc.stdin.close()
        relay_proc.terminate()
        relay_proc.wait(timeout=5)
