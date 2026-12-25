"""Step 2 (#2308) fix4: stale-daemon schema refusal hints on ``adapter.routes.send``."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.adapter import lark_auth
from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
import mobe.cli.runtime.entry  # noqa: F401
from mobe.core.edge.adapters.platform.lark.credentials import reauth
from mobe.core.edge.api.request_catalog.adapter.routes import SEND as CURRENT_SEND
from mobe.core.edge.api.request_catalog.registry import MethodRegistry
from mobe.kernel import DaemonRequestError, MethodError, MethodSpec, ipc_errors, listen_local_ipc

_STRING = {"type": "string", "minLength": 1}
_POSTS = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {"chatId": _STRING, "nativeMessageId": _STRING},
        "required": ["chatId", "nativeMessageId"],
        "additionalProperties": False,
    },
}
_LEGACY_SEND_B0AE2E0 = MethodSpec(
    name="adapter.routes.send",
    owner="daemon.adapters",
    params_schema={
        "type": "object",
        "properties": {"route": _STRING, "message": _STRING, "sender": _STRING},
        "required": ["route", "message", "sender"],
        "additionalProperties": False,
    },
    result_schema={
        "type": "object",
        "properties": {"ok": {"const": True}, "adapter": _STRING, "route": _STRING, "posts": _POSTS},
        "required": ["ok", "adapter", "route", "posts"],
        "additionalProperties": False,
    },
    errors=(
        MethodError(ipc_errors.INVALID_ARGUMENT),
        MethodError(ipc_errors.CALLER_NOT_AUTHORIZED),
        MethodError("ROUTE_NOT_FOUND"),
        MethodError(ipc_errors.USER_DELIVERY_UNAVAILABLE),
        MethodError(ipc_errors.USER_DELIVERY_FAILED),
        MethodError(ipc_errors.SUBMIT_OUTCOME_UNKNOWN),
    ),
    mode="unary",
    mutates=True,
    retry="never",
    audience=("local-operator",),
    confirmation="none",
)


class _RegistrySocketServer:
    """Isolated local IPC socket server dispatching frames through a real ``MethodRegistry``."""

    def __init__(self, socket_path: Path, registry: MethodRegistry) -> None:
        self.socket_path = socket_path
        self.registry = registry
        self.requests: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()
        assert self._ready.wait(5.0)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5.0)

    def _run(self) -> None:
        listener = listen_local_ipc(self.socket_path)
        listener.settimeout(0.2)
        self._ready.set()
        try:
            while not self._stop.is_set():
                try:
                    conn, _peer = listener.accept()
                except TimeoutError:
                    continue
                try:
                    data = bytearray()
                    while b"\n" not in data:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        data.extend(chunk)
                    if not data:
                        continue
                    frame = json.loads(data.decode("utf-8"))
                    self.requests.append(frame)
                    try:
                        result = self.registry.invoke(
                            None, frame["method"], frame.get("params") or {},
                            trusted_message_origin="ipc",
                        )
                        reply: dict[str, Any] = {
                            "version": 1, "id": frame["id"], "ok": True, "result": result,
                        }
                    except DaemonRequestError as error:
                        err_obj: dict[str, Any] = {"code": error.code, "message": str(error)}
                        if error.data is not None:
                            err_obj["data"] = error.data
                        reply = {"version": 1, "id": frame["id"], "ok": False, "error": err_obj}
                    conn.sendall(json.dumps(reply).encode("utf-8") + b"\n")
                finally:
                    conn.close()
        finally:
            listener.close()


def _make_registry(spec: MethodSpec, handler: Any) -> MethodRegistry:
    return MethodRegistry.from_bindings(((spec, handler),))


def _cli_env(tmp_path: Path, state_dir: Path) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    (home / "settings.json").write_text(json.dumps({"owner": "op", "nodeId": "n1"}), encoding="utf-8")
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "MOBE_HOME": str(home),
        "HARNESS_STATE_DIR": str(state_dir),
        "MOBE_NETWORK_ISOLATED": "1",
        "MOBE_SERVICE_AUTOINSTALL": "0",
    }


def _auth_status(token_status: str) -> dict[str, Any]:
    return {"appId": "cli_a", "identities": {"user": {"status": "ready", "tokenStatus": token_status}}}


def _reauth_runner(responses: list[dict[str, Any]]) -> Any:
    queue = list(responses)

    def run(args: Any, *, timeout: float) -> dict[str, Any]:
        del args, timeout
        return queue.pop(0)

    return run


def test_message_send_route_against_legacy_registry_socket_explains_restart(
    tmp_path: Path,
) -> None:
    mobe_bin = str(Path(sys.executable).with_name("mobe"))
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    handler_calls: list[dict[str, Any]] = []

    def handler(_app: Any, params: Any, *, trusted_message_origin: str | None = None) -> Any:
        handler_calls.append(dict(params))
        return {"ok": True, "adapter": "lark", "route": "group", "posts": []}

    server = _RegistrySocketServer(state_dir / "daemon.sock", _make_registry(_LEGACY_SEND_B0AE2E0, handler))
    server.start()
    env = _cli_env(tmp_path / "cli", state_dir)
    try:
        json_run = subprocess.run(
            [mobe_bin, "message", "send", "--from", "user:op", "--route", "group", "hello", "--json"],
            env=env, capture_output=True, text=True, timeout=20.0, check=False,
        )
        assert json_run.returncode == 1
        lines = [line for line in json_run.stdout.splitlines() if line.strip()]
        assert len(lines) == 1
        body = json.loads(lines[0])
        assert body["ok"] is False
        assert body["code"] == ipc_errors.INVALID_ARGUMENT
        assert "Not sent." in body["error"]
        assert "mobe daemon restart" in body["error"]
        assert body["data"]["nextSteps"] == ["mobe daemon restart"]
        assert len(server.requests) == 1
        assert handler_calls == []

        human_run = subprocess.run(
            [mobe_bin, "message", "send", "--from", "user:op", "--route", "group", "hello"],
            env=env, capture_output=True, text=True, timeout=20.0, check=False,
        )
        assert human_run.returncode == 1
        combined = human_run.stdout + human_run.stderr
        assert "Not sent." in combined
        assert "mobe daemon restart" in combined
        assert len(server.requests) == 2
        assert handler_calls == []
    finally:
        server.stop()


def test_lark_auth_check_and_complete_against_legacy_registry_then_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    home_dir = tmp_path / "home"
    state_dir.mkdir()
    home_dir.mkdir()
    (home_dir / "settings.json").write_text(json.dumps({"owner": "op", "nodeId": "n1"}), encoding="utf-8")
    state_path = state_dir / reauth.STATE_FILENAME
    monkeypatch.setenv("MOBE_HOME", str(home_dir))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(state_dir))
    monkeypatch.setenv("MOBE_NETWORK_ISOLATED", "1")
    monkeypatch.setenv("MOBE_SERVICE_AUTOINSTALL", "0")
    monkeypatch.setattr(reauth, "find_lark_cli", lambda: "/fake/lark-cli")
    monkeypatch.setattr(lark_auth, "_lark_auth_state_path", lambda: state_path)
    monkeypatch.setattr(lark_auth, "_canonical_lark_auth_state_path", lambda: state_path)
    monkeypatch.setattr(lark_auth, "_local_operator_identity", lambda: "user:op")
    monkeypatch.delenv(reauth.ENV_NOTIFY_ROUTE, raising=False)

    outbound_posts: list[dict[str, Any]] = []

    def handler(_app: Any, params: Any, *, trusted_message_origin: str | None = None) -> Any:
        outbound_posts.append(dict(params))
        return {
            "ok": True, "adapter": "lark", "route": "dm",
            "posts": [{"chatId": "oc_dm", "nativeMessageId": "om_1"}],
        }

    server = _RegistrySocketServer(state_dir / "daemon.sock", _make_registry(_LEGACY_SEND_B0AE2E0, handler))
    server.start()
    try:
        expired_status = _auth_status("expired")
        device_flow = {"device_code": "dc-1", "verification_uri_complete": "https://example.invalid/click", "expires_in": 600}

        monkeypatch.setattr(reauth, "make_cli_runner", lambda _exe: _reauth_runner([expired_status, device_flow]))
        check_human = CliRunner().invoke(
            _cli_root_app,
            ["adapter", "user-auth", "check", "--notify-route", "dm"],
        )
        assert check_human.exit_code == 0, check_human.output
        assert "通知没有发出去" in check_human.output
        assert "请重启 mobe 后台（mobe daemon restart）" in check_human.output
        assert "https://example.invalid/click" in check_human.output
        assert outbound_posts == []
        assert len(server.requests) == 1
        saved = reauth.load_state(state_path)
        assert saved is not None and saved.notified_at is None

        monkeypatch.setattr(reauth, "make_cli_runner", lambda _exe: _reauth_runner([expired_status]))
        check_json = CliRunner().invoke(_cli_root_app, ["adapter", "user-auth", "check", "--json"])
        assert check_json.exit_code == 0, check_json.output
        json_lines = [line for line in check_json.stdout.splitlines() if line.strip()]
        assert len(json_lines) == 1
        parsed = json.loads(json_lines[0])
        assert parsed["notified"] is False
        assert parsed["error"] == reauth.DAEMON_RESTART_REQUIRED
        assert outbound_posts == []
        assert len(server.requests) == 2

        monkeypatch.setattr(reauth, "make_cli_runner", lambda _exe: _reauth_runner([expired_status]))
        timer_record = lark_auth._lark_auth_timer_check()
        assert timer_record is not None
        assert timer_record["notified"] is False
        assert timer_record["notifyError"] == reauth.DAEMON_RESTART_REQUIRED

        server.registry = _make_registry(CURRENT_SEND, handler)
        monkeypatch.setattr(reauth, "make_cli_runner", lambda _exe: _reauth_runner([expired_status]))
        after_restart = CliRunner().invoke(_cli_root_app, ["adapter", "user-auth", "check", "--json"])
        assert after_restart.exit_code == 0, after_restart.output
        restarted_payload = json.loads(after_restart.stdout)
        assert restarted_payload["notified"] is True
        assert "error" not in restarted_payload
        assert len(outbound_posts) == 1

        server.registry = _make_registry(_LEGACY_SEND_B0AE2E0, handler)
        ready_status = _auth_status("valid")
        monkeypatch.setattr(reauth, "make_cli_runner", lambda _exe: _reauth_runner([{"ok": True}, ready_status]))
        complete_human = CliRunner().invoke(_cli_root_app, ["adapter", "user-auth", "complete"])
        assert complete_human.exit_code == 0, complete_human.output
        assert "授权已完成，但通知没有发出去" in complete_human.output
        assert "请重启 mobe 后台（mobe daemon restart）" in complete_human.output
        assert "不用重新授权" in complete_human.output
        assert "后再试" not in complete_human.output
        assert len(outbound_posts) == 1

        reauth.save_state(
            state_path,
            reauth.ReauthState(
                app_id="cli_a", device_code="dc-2", verification_url="https://example.invalid/2",
                expires_at=9999999999.0, notify_route="dm",
            ),
        )
        monkeypatch.setattr(reauth, "make_cli_runner", lambda _exe: _reauth_runner([{"ok": True}, ready_status]))
        complete_json = CliRunner().invoke(_cli_root_app, ["adapter", "user-auth", "complete", "--json"])
        assert complete_json.exit_code == 0, complete_json.output
        c_lines = [line for line in complete_json.stdout.splitlines() if line.strip()]
        assert len(c_lines) == 1
        c_body = json.loads(c_lines[0])
        assert c_body["status"] == "authorized"
        assert c_body["error"] == reauth.DAEMON_RESTART_REQUIRED
    finally:
        server.stop()


def test_ambiguous_route_invalid_argument_is_not_mistaken_for_stale_daemon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def ambiguous_request(method: str, params: dict[str, Any], **_kwargs: Any) -> Any:
        del method, params
        raise _cli_support.CliError(
            ipc_errors.INVALID_ARGUMENT,
            "more than one configured adapter has this route; rename one",
        )

    monkeypatch.setattr(_cli_support, "_daemon_request", ambiguous_request)
    res = CliRunner().invoke(
        _cli_root_app,
        ["message", "send", "--from", "user:op", "--route", "dup", "hello", "--json"],
    )
    assert res.exit_code == 1
    body = json.loads(res.stdout)
    assert body["code"] == ipc_errors.INVALID_ARGUMENT
    assert "more than one configured adapter" in body["error"]
    assert "mobe daemon restart" not in body["error"]
    assert "data" not in body or body["data"] is None

    state_path = tmp_path / reauth.STATE_FILENAME
    reauth.save_state(state_path, reauth.ReauthState(notify_route="dup"))
    monkeypatch.setattr(reauth, "find_lark_cli", lambda: "/fake/lark-cli")
    monkeypatch.setattr(lark_auth, "_lark_auth_state_path", lambda: state_path)
    monkeypatch.setattr(lark_auth, "_canonical_lark_auth_state_path", lambda: state_path)
    monkeypatch.setattr(lark_auth, "_local_operator_identity", lambda: "user:op")
    expired = _auth_status("expired")
    flow = {"device_code": "dc-x", "verification_uri_complete": "https://example.invalid/x", "expires_in": 600}
    monkeypatch.setattr(reauth, "make_cli_runner", lambda _exe: _reauth_runner([expired, flow]))
    timer_rec = lark_auth._lark_auth_timer_check()
    assert timer_rec is not None
    assert timer_rec["notifyError"] == "CliError"
    assert timer_rec["notifyError"] != reauth.DAEMON_RESTART_REQUIRED


@pytest.mark.parametrize(
    ("cli_args", "local_refusal"),
    [
        (["message", "send", "--from", "user:op", "--route", "", "hello"], "must not be empty"),
        (["message", "send", "--from", "user:op", "--route", "   ", "hello"], "must not be empty"),
        (["message", "send", "--from", "user:op", "--route", "dm", "--adapter", "", "hello"], "must not be empty"),
        (["message", "send", "--from", "user:op", "--route", "dm", "--adapter", "   ", "hello"], "must not be empty"),
        (["message", "send", "--from", "", "--route", "dm", "hello"], "must not be empty"),
        (["message", "send", "--from", "   ", "--route", "dm", "hello"], "must not be empty"),
        (["message", "send", "--from", "user:op", "--on-behalf-of", "", "--route", "dm", "hello"], "cannot be combined"),
        (["message", "send", "--from", "user:op", "--on-behalf-of", "agent:op:n1:a", "--route", "dm", "hello"], "cannot be combined"),
        (["message", "send", "--from", "user:op", "--route", "dm", "--file", ""], None),
        (["message", "send", "--from", "user:op", "--route", "dm", "--image", ""], None),
    ],
    ids=[
        "empty-route", "space-route", "empty-adapter", "space-adapter",
        "empty-from", "space-from", "empty-obo", "agent-obo",
        "empty-file", "empty-image",
    ],
)
def test_current_registry_boundary_cli_args_never_trigger_restart_hint(
    tmp_path: Path, cli_args: list[str], local_refusal: str | None
) -> None:
    mobe_bin = str(Path(sys.executable).with_name("mobe"))
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    server_calls: list[dict[str, Any]] = []

    def current_handler(_app: Any, params: Any, *, trusted_message_origin: str | None = None) -> Any:
        server_calls.append(dict(params))
        raise DaemonRequestError(ipc_errors.ATTACHMENT_PATH_REFUSED, f"refused: {params.get('route')}")

    server = _RegistrySocketServer(state_dir / "daemon.sock", _make_registry(CURRENT_SEND, current_handler))
    server.start()
    try:
        res = subprocess.run(
            [mobe_bin, *cli_args, "--json"],
            env=_cli_env(tmp_path / "cli", state_dir),
            capture_output=True, text=True, timeout=20.0, check=False,
        )
        assert res.returncode == 1
        sends = [frame for frame in server.requests if frame["method"] == "adapter.routes.send"]
        assert len(sends) == len(server_calls) == (0 if local_refusal else 1)
        combined = res.stdout + res.stderr
        assert "mobe daemon restart" not in combined
        assert "older than this command" not in combined
        lines = [line for line in res.stdout.splitlines() if line.strip()]
        assert len(lines) == 1
        body = json.loads(lines[0])
        assert body["ok"] is False
        expected = ipc_errors.INVALID_ARGUMENT if local_refusal else ipc_errors.ATTACHMENT_PATH_REFUSED
        assert body["code"] == expected
        assert (local_refusal or "refused: dm") in body["error"]
    finally:
        server.stop()


@pytest.mark.parametrize(
    ("extra", "restart"), [([], True), (["--adapter", "lark"], False)], ids=["operator-text", "with-adapter"],
)
def test_the_previous_daemon_with_the_switch_off_explains_restart_only_for_operator_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: list[str], restart: bool
) -> None:
    from mobe.core.app.application.actors.agents_admin.adapters import _require_route_send_enabled

    monkeypatch.delenv("MOBE_ROUTE_SEND", raising=False)
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    def turned_off(_app: Any, _params: Any, *, trusted_message_origin: str | None = None) -> Any:
        _require_route_send_enabled({}, via="session")

    server = _RegistrySocketServer(state_dir / "daemon.sock", _make_registry(CURRENT_SEND, turned_off))
    server.start()
    try:
        res = subprocess.run(
            [str(Path(sys.executable).with_name("mobe")), "message", "send", "--from", "user:op",
             "--route", "dm", *extra, "hello", "--json"],
            env=_cli_env(tmp_path / "cli", state_dir),
            capture_output=True, text=True, timeout=20.0, check=False,
        )
    finally:
        server.stop()
    assert res.returncode == 1
    assert ("mobe daemon restart" in json.loads(res.stdout)["error"]) is restart
    assert len(server.requests) == 1


def test_the_notice_reports_restart_when_the_previous_daemon_has_the_switch_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mobe.core.app.application.actors.agents_admin.adapters import _require_route_send_enabled
    from mobe.error.domain import DaemonRestartRequiredError

    monkeypatch.delenv("MOBE_ROUTE_SEND", raising=False)

    def previous_daemon(method: str, params: dict[str, Any], **_kwargs: Any) -> Any:
        del method, params
        try:
            _require_route_send_enabled({}, via="session")
        except DaemonRequestError as error:
            raise _cli_support.CliError(error.code, str(error), error.data) from error

    monkeypatch.setattr(_cli_support, "_daemon_request", previous_daemon)
    monkeypatch.setattr(lark_auth, "_local_operator_identity", lambda: "user:op")
    with pytest.raises(DaemonRestartRequiredError):
        lark_auth._lark_auth_send("dm", "link text")
