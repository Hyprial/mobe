"""Transport implementation selection stays explicit and fail-closed."""

from types import SimpleNamespace

import pytest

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
    monkeypatch.setenv("MOBE_TRANSPORT_IMPL", "rust")
    monkeypatch.setattr(
        "mobe.core.edge.adapters.transport.transport.native.selection.load_rust_transport",
        lambda: (_ for _ in ()).throw(ImportError("missing extension")),
    )

    with pytest.raises(TransportImplementationError) as raised:
        build_native_transport(SimpleNamespace(), implementation=None)

    assert raised.value.event == "zenoh.transport.impl_unavailable"
    assert "missing extension" in raised.value.fields["reason"]
