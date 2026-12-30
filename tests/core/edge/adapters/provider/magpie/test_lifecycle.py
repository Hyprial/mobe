import json
import os
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.provider.magpie import (
    MagpieManagement,
    MagpieProvider,
    admin,
    gateway,
    service,
)
from mobe.core.runtime.ports import ModelProviderError


@pytest.mark.parametrize(
    ("status", "action"),
    [
        (b"the magpie service isn't installed", ("daemon", "install", "--no-web")),
        (b"the magpie service is not running", ("daemon", "start")),
    ],
)
def test_cold_start_reprobes_after_command(tmp_path, monkeypatch, status, action):
    calls = []
    attempts = iter(
        [None, None, None, (SimpleNamespace(url="http://127.0.0.1:1"), ("one",))]
    )
    monkeypatch.setattr(service, "_online", lambda: next(attempts))

    def run(*args):
        calls.append(args)
        return status if args == ("daemon", "status") else b""

    monkeypatch.setattr(service, "command", run)
    assert MagpieProvider(tmp_path).prepare_model("one").model_id == "one"
    assert calls == [("daemon", "status"), action]


def test_successful_start_command_with_no_gateway_times_out(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "_online", lambda: None)
    monkeypatch.setattr(service, "resolve", lambda _tool: "/fake/magpie")
    monkeypatch.setattr(service, "receipt_path", lambda: tmp_path / "missing" / "gateway.json")
    monkeypatch.setattr(
        service, "command", lambda *args: b"the magpie service is not running"
    )
    clock = iter([0, 1, 6])
    monkeypatch.setattr(
        service,
        "time",
        SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda _: None),
    )
    with pytest.raises(ModelProviderError, match="gateway_offline"):
        MagpieProvider(tmp_path).prepare_model("one")


def _gateway_answering(monkeypatch, catalog):
    monkeypatch.setattr(service, "discover", lambda: SimpleNamespace(url="http://127.0.0.1:1", catalog=catalog))


def _raising(error):
    def catalog():
        raise error

    return catalog


def _reads(provider):
    return (
        lambda: provider.prepare_model("one"),
        provider.list_models,
        lambda: provider.ready(connect_only=True),
    )


@pytest.mark.parametrize("error", [
    ModelProviderError("gateway_offline"),
    ModelProviderError("gateway_response", detail="timeout"),
])
def test_without_a_service_manager_a_silent_gateway_asks_the_user_to_open_it(monkeypatch, tmp_path, error):
    monkeypatch.setattr(service, "user_service_manager", lambda: None)
    monkeypatch.setattr(service, "resolve", lambda _tool: "/fake/magpie")
    monkeypatch.setattr(service, "receipt_path", lambda: tmp_path / "missing" / "gateway.json")
    monkeypatch.setattr(service, "command", lambda *_: pytest.fail("unexpected service command"))
    _gateway_answering(monkeypatch, _raising(error))
    for read in _reads(MagpieProvider(tmp_path)):
        with pytest.raises(ModelProviderError, match="service_manager_unavailable") as refused:
            read()
        assert "magpie serve" in refused.value.guidance
        assert "magpie autostart on" in refused.value.guidance
    assert not list(tmp_path.iterdir())


def test_without_a_service_manager_a_running_gateway_is_used(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "user_service_manager", lambda: None)
    monkeypatch.setattr(service, "command", lambda *_: pytest.fail("unexpected service command"))
    _gateway_answering(monkeypatch, lambda: ("one",))
    provider = MagpieProvider(tmp_path)
    assert provider.prepare_model("one").gateway_url == "http://127.0.0.1:1"
    assert provider.list_models() == ("one",)


def test_without_a_service_manager_other_failures_keep_their_reason(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "user_service_manager", lambda: None)
    _gateway_answering(monkeypatch, _raising(ModelProviderError("gateway_identity")))
    with pytest.raises(ModelProviderError, match="gateway_identity"):
        MagpieProvider(tmp_path).prepare_model("one")


@pytest.mark.parametrize("manager", ["systemd", "launchd"])
def test_with_a_service_manager_a_silent_gateway_keeps_its_reason(monkeypatch, tmp_path, manager):
    monkeypatch.setattr(service, "user_service_manager", lambda: manager)
    monkeypatch.setattr(service, "resolve", lambda _tool: None)
    monkeypatch.setattr(service, "receipt_path", lambda: tmp_path / "missing" / "gateway.json")
    _gateway_answering(monkeypatch, _raising(ModelProviderError("gateway_offline")))
    provider = MagpieProvider(tmp_path)
    for read in (provider.list_models, lambda: provider.ready(connect_only=True)):
        with pytest.raises(ModelProviderError, match="gateway_offline"):
            read()


@pytest.fixture
def machine(monkeypatch, tmp_path):
    """A machine whose gateway address is taken, but where nobody listens until a test does."""

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setattr(service, "user_service_manager", lambda: "systemd")
    monkeypatch.setattr(gateway, "PROBE_TIMEOUT", 5)
    (tmp_path / "bin").mkdir()

    def leave(*traces):
        if "program" in traces:
            program = tmp_path / "bin" / ("magpie.exe" if os.name == "nt" else "magpie")
            program.write_bytes(b"")
            program.chmod(0o700)
        if "receipt" in traces:
            (tmp_path / "config/magpie").mkdir(parents=True)
            (tmp_path / "config/magpie/gateway.json").write_text("{}")

    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        monkeypatch.setenv("MAGPIE_ADDR", f"127.0.0.1:{reserved.getsockname()[1]}")
        yield SimpleNamespace(leave=leave, listen=reserved.listen)


@pytest.mark.parametrize(("traces", "manager", "problem"), [
    ((), "systemd", "not-installed"),
    ((), None, "not-installed"),
    (("program",), "systemd", "not-running"),
    (("program",), None, "not-running"),
    (("receipt",), "launchd", "not-running"),
])
def test_a_closed_gateway_names_the_problem_and_touches_nothing(
    machine, monkeypatch, tmp_path, traces, manager, problem
):
    machine.leave(*traces)
    monkeypatch.setattr(service, "user_service_manager", lambda: manager)
    monkeypatch.setattr(service, "command", lambda *_: pytest.fail("a read ran a Magpie command"))
    before = set(tmp_path.rglob("*"))
    with pytest.raises(ModelProviderError) as refused:
        MagpieProvider(tmp_path / "private").list_models()
    assert refused.value.problem == problem
    assert bool(refused.value.guidance) is (manager is None and problem == "not-running")
    assert set(tmp_path.rglob("*")) == before


@pytest.mark.parametrize("read", [MagpieProvider.list_models, lambda provider: provider.prepare_model("one")])
def test_a_hung_gateway_is_unknown_and_answers_soon(machine, monkeypatch, tmp_path, read):
    machine.leave("program", "receipt")
    monkeypatch.setattr(gateway, "PROBE_TIMEOUT", 0.2)
    machine.listen()
    monkeypatch.setattr(service, "command", lambda *_: pytest.fail("a hung gateway was started again"))
    began = time.monotonic()
    with pytest.raises(ModelProviderError) as refused:
        read(MagpieProvider(tmp_path))
    assert refused.value.problem == "unknown"
    assert time.monotonic() - began < 2


@pytest.mark.parametrize(("traces", "problem"), [((), "not-installed"), (("receipt",), "not-running")])
def test_a_launch_without_the_program_names_the_problem(machine, tmp_path, traces, problem):
    machine.leave(*traces)
    with pytest.raises(ModelProviderError, match="service_missing") as refused:
        MagpieProvider(tmp_path / "private").prepare_model("one")
    assert refused.value.problem == problem


def test_only_the_launch_starts_a_stopped_gateway(machine, monkeypatch, tmp_path):
    machine.leave("program")
    calls, models = [], ["one"]

    def run(*args):
        calls.append(args)
        if args == ("daemon", "start"):
            _gateway_answering(monkeypatch, lambda: tuple(models))
        return b"the magpie service is not running"

    monkeypatch.setattr(service, "command", run)
    provider = MagpieProvider(tmp_path / "private")
    with pytest.raises(ModelProviderError):
        provider.list_models()
    assert calls == []
    assert provider.prepare_model("one").model_id == "one"
    assert calls == [("daemon", "status"), ("daemon", "start")]
    with pytest.raises(ModelProviderError, match="model_not_found"):
        provider.prepare_model("two")
    models.clear()
    with pytest.raises(ModelProviderError, match="no_models"):
        provider.prepare_model("one")


@pytest.mark.parametrize("connect_only", [True, False])
def test_admin_rejects_mismatched_receipt_before_key_creation(tmp_path, monkeypatch, connect_only):
    provider = MagpieProvider(tmp_path)
    monkeypatch.setattr(
        service, "_online", lambda: (SimpleNamespace(url="http://127.0.0.1:1"), ())
    )
    monkeypatch.setattr(
        admin,
        "discover",
        lambda *, require_receipt: SimpleNamespace(url="http://127.0.0.1:2"),
    )
    monkeypatch.setattr(
        admin, "command", lambda *args, **kwargs: pytest.fail("unexpected key command")
    )
    with pytest.raises(ModelProviderError, match="gateway_identity"):
        MagpieManagement(provider).open_session(connect_only=connect_only)
    assert not (tmp_path / "admin.json").exists()


@pytest.mark.parametrize("connect_only", [True, False])
def test_concurrent_admin_reuses_pending_creation_after_unknown_result(
    tmp_path, monkeypatch, connect_only
):
    keys = {}
    grants = []
    secret = []
    argv = []
    provider = MagpieProvider(tmp_path)
    key_id = "ab" * 12

    def request(path, *, token):
        assert path == "/v1/magpie/admin/providers" and token == secret[0] and grants
        return {"providers": [], "gateway": {}}

    gateway = SimpleNamespace(
        url="http://127.0.0.1:13579", get=request, verify=lambda: None
    )
    monkeypatch.setattr(admin, "discover", lambda *, require_receipt: gateway)
    monkeypatch.setattr(service, "_online", lambda: (gateway, ()))

    def run(*args, input_value=b""):
        argv.append(args)
        if args[1] == "list":
            rows = [
                f"{ident}  {name}  enabled  …{secret[0][-4:]}"
                for ident, name in keys.items()
            ]
            return ("ID  NAME  STATE  GATEWAY KEY\n" + "\n".join(rows)).encode()
        if args[1] == "add":
            keys[key_id] = args[2]
            secret.append(input_value.decode())
            raise ModelProviderError("service_unavailable")
        assert args == ("gateway-key", "admin", key_id, "local")
        grants.append(key_id)
        return b""

    monkeypatch.setattr(admin, "command", run)
    monkeypatch.setattr(service, "command", lambda *_: pytest.fail("unexpected service command"))
    monkeypatch.setattr(service, "locked", lambda *_: pytest.fail("unexpected service lock"))
    management = MagpieManagement(provider)

    def initialize():
        if connect_only:
            management.open_session(connect_only=True)
        else:
            management.ensure_admin()

    with pytest.raises(ModelProviderError, match="service_unavailable"):
        initialize()
    record = tmp_path / "admin.json"
    assert json.loads(record.read_bytes())["phase"] == "pending"
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: initialize(), range(2)))
    assert json.loads(record.read_bytes())["phase"] == "active"
    assert len(secret) == len(grants) == 1
    assert all(args[0] == "gateway-key" for args in argv)
    assert secret[0] not in repr(argv)
