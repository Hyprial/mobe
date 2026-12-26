"""U1 authorization and real CLI/catalog surfaces, with isolated state only."""
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from mobe.core.app.application import DaemonApplication
import mobe.identity as identity
from mobe.kernel import DaemonRequestError
from mobe.cli.commands.common.root import app as cli
import mobe.cli.runtime.entry  # noqa: F401
from tests.support.user_keys import database


def policy():
    core = getattr(identity, "UserKey", None)
    assert core is not None, "user-key core required"
    from mobe.core.app.user_key.policy import Caller, RateLimiter, authorize
    return core, Caller, RateLimiter, authorize


PURPOSES = json.loads((Path(__file__).resolve().parents[3] / "contract/fixtures/user-key/purposes.json").read_text())["reserved"]


@pytest.mark.parametrize("purpose", PURPOSES)
@pytest.mark.parametrize("kind", ["operator", "daemon", "session", "squire", "adapter", "channel"])
def test_reserved_purpose_caller_matrix(purpose, kind):
    UserKey, Caller, _, authorize = policy()
    caller = Caller(kind, "user:alice", frozenset())
    allowed = kind == "operator" or (kind == "daemon" and purpose == "orgfs.commit-as-user")
    if allowed:
        authorize(caller, purpose, owner="alice")
    else:
        with pytest.raises(UserKey.Error) as caught:
            authorize(caller, purpose, owner="alice")
        assert caught.value.code == "CALLER_NOT_AUTHORIZED"


def test_internal_derived_and_ledger_rate():
    UserKey, Caller, RateLimiter, authorize = policy()
    caller = Caller("daemon", "daemon", frozenset(), operator_initiated=True)
    authorize(caller, "revocation-ledger.append", owner="alice")
    limiter = RateLimiter()
    for _ in range(60):
        limiter.consume(caller, "revocation-ledger.append", 1000)
    with pytest.raises(UserKey.Error) as caught:
        limiter.consume(caller, "revocation-ledger.append", 1000)
    assert caught.value.code == "RATE_LIMITED"
    limiter.consume(caller, "revocation-ledger.append", 1060)
    for _ in range(100):
        limiter.consume(caller, "orgfs.commit-as-user", 1000)
    assert limiter.internal_commits == 100


@pytest.mark.parametrize("command", [["status"], ["rotate"], ["renew"], ["revoke", "--device", "test-device"]])
def test_agent_session_cli_reaches_the_daemon(command, monkeypatch):
    from mobe.cli.commands.common.services import get_services
    monkeypatch.setenv("MOBE_WORKER_ACTOR", "synthetic-worker")
    calls = []

    def request(_self, method, params):
        calls.append(method)
        return {"state": "unavailable"}

    monkeypatch.setattr(type(get_services().runtime), "request", request)
    result = CliRunner().invoke(cli, ["user", "key", *command, "--json"])
    assert result.exit_code == 0, result.output
    assert calls == [f"userKey.{command[0]}"]


def test_ipc_reserved_purpose_and_lifecycle_refuse(tmp_path, monkeypatch):
    from tests.daemon.ipc.owner_topology.support import OPERATOR_SHELL, place_peer

    app = object.__new__(DaemonApplication)
    app._restore_done = threading.Event()
    app._restore_done.set()
    app._inbox = app._harnesses = app._presence = object()
    app.owner = "alice"
    app.state_dir = tmp_path / "state"
    app.mobe_home = tmp_path
    place_peer(app, monkeypatch, OPERATOR_SHELL)
    for method, params in [
        ("userKey.sign", {"purpose": "org.join", "payload": {}}),
        ("userKey.rotate", {}), ("userKey.revoke", {"deviceUid": "synthetic"}),
        ("userKey.renew", {}),
    ]:
        with pytest.raises(DaemonRequestError) as caught:
            app.handle(method, params, _trusted_message_origin="ipc")
        assert caught.value.code == "USER_KEY_UNBOUND"
    assert app.handle("userKey.status", {}, _trusted_message_origin="ipc")["state"] == "unavailable"
    assert not database(tmp_path / "state").exists() and not list(tmp_path.rglob("key.json"))


def _app(tmp_path):
    app = object.__new__(DaemonApplication)
    app._restore_done = threading.Event()
    app._restore_done.set()
    app._inbox = app._harnesses = app._presence = object()
    app.owner = "alice"
    app.state_dir = tmp_path / "state"
    app.mobe_home = tmp_path
    return app


@pytest.mark.parametrize("method", [
    "userKey.sign", "userKey.status", "userKey.rotate", "userKey.revoke", "userKey.renew",
])
@pytest.mark.parametrize("origin,code", [("worker", "LOCAL_OPERATOR_REQUIRED"), ("mobile", "LOCAL_OPERATOR_REQUIRED"),
                                         ("ipc", "INVALID_ARGUMENT")])
def test_registry_preauthorizes_before_schema_validation(tmp_path, method, origin, code):
    from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY

    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            _app(tmp_path), method, {"actor": "synthetic-worker", "caller": "operator"},
            trusted_message_origin=origin,
        )
    assert caught.value.code == code


@pytest.mark.parametrize("method", [
    "userKey.sign", "userKey.status", "userKey.rotate", "userKey.revoke", "userKey.renew",
])
@pytest.mark.parametrize("origin", ["worker", "mobile", "http"])
def test_direct_dispatch_refuses_a_relayed_origin(tmp_path, method, origin):
    """The public member checks the origin itself, without the registry's preauthorize step."""
    with pytest.raises(DaemonRequestError) as caught:
        _app(tmp_path).dispatch_user_key(method, {}, trusted_message_origin=origin)
    assert caught.value.code == "LOCAL_OPERATOR_REQUIRED"


@pytest.mark.parametrize("origin", [None, "daemon"])
def test_in_process_caller_does_not_sign_as_the_operator(tmp_path, origin):
    from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY

    app = _app(tmp_path)
    app._ipc_peer = None
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app, "userKey.sign", {"purpose": "org.join", "payload": {}}, trusted_message_origin=origin,
        )
    assert caught.value.code == "CALLER_NOT_AUTHORIZED"


def test_an_agent_session_signs_as_the_operator(tmp_path, monkeypatch):
    app = _app(tmp_path)
    seen = []
    signer = SimpleNamespace(sign=lambda purpose, payload, caller: seen.append(caller) or {"signed": True})
    monkeypatch.setattr(app, "_user_key_signer", signer, raising=False)
    params = {"purpose": "org.join", "payload": {}, "actor": "agent:alice:node:worker", "sessionRef": "synthetic"}
    assert app.handle("userKey.sign", params, _trusted_message_origin="ipc") == {"envelope": {"signed": True}}
    assert (seen[0].classification, seen[0].actor) == ("operator", "user:alice")


def test_renew_is_registry_only_and_fails_closed_when_unbound(tmp_path, monkeypatch):
    from mobe.core.edge.api.ipc import router
    from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY, MethodRegistry
    from tests.daemon.ipc.owner_topology.support import OPERATOR_SHELL, place_peer

    app = place_peer(_app(tmp_path), monkeypatch, OPERATOR_SHELL)
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, "userKey.renew", {}, trusted_message_origin="ipc")
    assert caught.value.code == "USER_KEY_UNBOUND"

    # Removing the binding cannot expose a legacy handler or prefix guard.
    registry = MethodRegistry()
    registry.freeze()
    monkeypatch.setattr(router, "METHOD_REGISTRY", registry)
    def no_signer(*args, **kwargs):
        pytest.fail("unbound method must not reach user-key service through legacy routing")
    monkeypatch.setattr("mobe.core.app.user_key.ipc.signer_for", no_signer)
    for origin in ("ipc", "worker"):
        with pytest.raises(DaemonRequestError) as missing:
            app.handle("userKey.renew", {}, _trusted_message_origin=origin)
        assert missing.value.code == "METHOD_NOT_FOUND"
    assert not database(tmp_path / "state").exists() and not list(tmp_path.rglob("key.json"))
