"""Transport implementation selection stays explicit and fail-closed."""

from errno import EADDRINUSE
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.transport.transport.native import loader
from mobe.core.edge.adapters.transport.transport.native.selection import (
    TransportImplementationError,
    build_native_transport,
    select_transport_impl,
)


def test_selection_defaults_to_python(monkeypatch):
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)

    selected = select_transport_impl()

    assert selected.implementation == "python"
    assert selected.source == "default"


@pytest.mark.parametrize("value", ["python", "rust"])
def test_selection_accepts_explicit_implementations(monkeypatch, value):
    monkeypatch.setenv("MOBE_TRANSPORT_IMPL", value)

    selected = select_transport_impl()

    assert selected.implementation == value
    assert selected.source == "env"


def test_selection_rejects_invalid_value(monkeypatch):
    monkeypatch.setenv("MOBE_TRANSPORT_IMPL", "native")

    with pytest.raises(TransportImplementationError) as raised:
        select_transport_impl()

    assert raised.value.event == "zenoh.transport.impl_invalid"
    assert raised.value.fields == {"implementation": "native"}


def test_rust_selection_fails_without_binding(monkeypatch):
    def import_missing(_name):
        raise ImportError("missing extension")

    monkeypatch.setenv("MOBE_TRANSPORT_IMPL", "rust")
    monkeypatch.setattr(loader, "importlib", SimpleNamespace(import_module=import_missing))

    with pytest.raises(TransportImplementationError) as raised:
        build_native_transport(SimpleNamespace(), selection=select_transport_impl())

    assert raised.value.event == "zenoh.transport.impl_unavailable"
    assert "missing extension" in raised.value.fields["reason"]


def test_the_builder_never_selects_by_itself(monkeypatch):
    monkeypatch.setenv("MOBE_TRANSPORT_IMPL", "rust")

    with pytest.raises(TypeError, match="needs a selection or implementation"):
        build_native_transport(SimpleNamespace())


def test_rust_selection_fails_on_abi_mismatch(monkeypatch):
    module = SimpleNamespace(**dict.fromkeys(loader._REQUIRED_EXPORTS))
    module.TRANSPORT_ABI_VERSION = loader.TRANSPORT_ABI_VERSION + 1
    actors = SimpleNamespace(transport=module)
    monkeypatch.setattr(loader, "importlib", SimpleNamespace(import_module=lambda _name: actors))

    with pytest.raises(TransportImplementationError) as raised:
        build_native_transport(SimpleNamespace(), implementation="rust")

    assert raised.value.event == "zenoh.transport.impl_unavailable"
    assert "transport ABI version" in raised.value.fields["reason"]


def test_rust_selection_refuses_binding_without_zenoh_version(monkeypatch):
    exports = dict.fromkeys(loader._REQUIRED_EXPORTS)
    exports.pop("ZENOH_VERSION", None)
    exports["TRANSPORT_ABI_VERSION"] = loader.TRANSPORT_ABI_VERSION
    actors = SimpleNamespace(transport=SimpleNamespace(**exports))
    monkeypatch.setattr(loader, "importlib", SimpleNamespace(import_module=lambda _name: actors))

    with pytest.raises(loader.RustBindingUnavailable, match="ZENOH_VERSION"):
        loader.load_rust_transport()


def _compiled_module(*methods):
    exports = dict.fromkeys(loader._REQUIRED_EXPORTS)
    exports["TRANSPORT_ABI_VERSION"] = loader.TRANSPORT_ABI_VERSION
    exports["ZENOH_VERSION"] = "compiled-version"
    exports["Transport"] = type("Transport", (), dict.fromkeys(methods, lambda self: None))
    return SimpleNamespace(**exports)


QUERY_CONTROL = ("validate_endpoints", "drain_queries", "resume_queries")


def test_rust_loader_accepts_a_binding_with_query_control(monkeypatch):
    module = _compiled_module(*QUERY_CONTROL)
    actors = SimpleNamespace(transport=module)
    monkeypatch.setattr(loader, "importlib", SimpleNamespace(import_module=lambda _name: actors))

    assert loader.load_rust_transport() is module


@pytest.mark.parametrize("missing", QUERY_CONTROL)
def test_rust_loader_refuses_an_outdated_binding_and_names_the_method(monkeypatch, missing):
    module = _compiled_module(*(name for name in QUERY_CONTROL if name != missing))
    actors = SimpleNamespace(transport=module)
    monkeypatch.setattr(loader, "importlib", SimpleNamespace(import_module=lambda _name: actors))

    with pytest.raises(loader.RustBindingUnavailable, match=f"no {missing};.*must be rebuilt"):
        loader.load_rust_transport()


@pytest.mark.parametrize(
    "error", [OSError(EADDRINUSE, "Address already in use"), KeyboardInterrupt()],
    ids=["bind-error", "interrupt"],
)
def test_rust_open_failure_is_not_an_implementation_selection_error(error, default_runtime_tuning):
    def open_transport(**_config):
        raise error

    config = SimpleNamespace(
        listen=(),
        connect=(),
        mode="peer",
        lease_ms=30000,
        keep_alive=4,
        connect_retry_initial_ms=500,
        connect_retry_max_ms=8000,
        connect_retry_multiplier=2.0,
        multicast_scouting=False,
        gossip_scouting=False,
        shared_memory=False,
        runtime_tuning=lambda: default_runtime_tuning,
    )
    with pytest.raises(type(error)) as raised:
        build_native_transport(
            config, implementation="rust",
            rust_module=SimpleNamespace(Transport=open_transport, ZENOH_VERSION="compiled-version"),
        )

    assert raised.value is error


def test_rust_loader_does_not_wrap_keyboard_interrupt(monkeypatch):
    interrupt = KeyboardInterrupt()

    def interrupt_load(_name):
        raise interrupt

    monkeypatch.setattr(loader, "importlib", SimpleNamespace(import_module=interrupt_load))

    with pytest.raises(KeyboardInterrupt) as raised:
        build_native_transport(SimpleNamespace(), implementation="rust")

    assert raised.value is interrupt
