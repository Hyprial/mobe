"""Runtime conformance tests for edge.api adapter port and removal protocol."""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.wiring.services import _WiringServicesMixin
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.edge.api.interface import AdapterPort, AdapterRemoval
from mobe.core.edge.api.request_catalog.preview import PreviewRegistry
from tests.support.application_port import FakeAdapterPort, FakeAdapterRemoval


def _app(tmp_path: Path) -> DaemonApplication:
    return DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id="node-adapter-port-check",
        mobe_home=tmp_path,
        owner="owner",
        **daemon_dependencies(),
    )


def test_adapter_ports_are_runtime_checkable_and_satisfied_by_daemon_application(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path)
    try:
        assert isinstance(app, AdapterPort)
        service = app.adapter_removal_service()
        assert isinstance(service, AdapterRemoval)
        previews = app.adapter_remove_previews
        assert isinstance(previews, PreviewRegistry)
        assert previews is app._adapter_remove_previews
        with pytest.raises(AttributeError):
            app.adapter_remove_previews = PreviewRegistry(epoch=app.epoch)  # type: ignore[misc]
        assert DaemonApplication.agent_adapter_bindings is _WiringServicesMixin.agent_adapter_bindings
    finally:
        app._close()
        app._close_home_lease()


def test_fake_adapter_port_bases_satisfy_ports_and_raise_named_not_implemented() -> None:
    adapter = FakeAdapterPort()
    removal = FakeAdapterRemoval()

    assert isinstance(adapter, AdapterPort)
    assert isinstance(removal, AdapterRemoval)

    adapter_calls = (
        ("adapter_remove_previews", lambda: adapter.adapter_remove_previews),
        ("adapter_list", lambda: adapter.adapter_list()),
        ("adapter_status", lambda: adapter.adapter_status({})),
        ("adapter_start", lambda: adapter.adapter_start({})),
        ("adapter_stop", lambda: adapter.adapter_stop({})),
        ("adapter_reload", lambda: adapter.adapter_reload()),
        ("adapter_register", lambda: adapter.adapter_register({})),
        ("adapter_onboard", lambda: adapter.adapter_onboard({}, action="begin")),
        ("adapter_routes", lambda: adapter.adapter_routes({}, action="list")),
        ("adapter_routes_send", lambda: adapter.adapter_routes_send({})),
        ("adapter_identities_list", lambda: adapter.adapter_identities_list({})),
        ("adapter_identities_sync", lambda: adapter.adapter_identities_sync({})),
        ("adapter_authorization_status", lambda: adapter.adapter_authorization_status({})),
        (
            "adapter_authorization_operation",
            lambda: adapter.adapter_authorization_operation({}, action="operation"),
        ),
        ("agent_adapter_bindings", lambda: adapter.agent_adapter_bindings(object())),
        ("adapter_removal_service", lambda: adapter.adapter_removal_service()),
    )
    for name, call in adapter_calls:
        with pytest.raises(NotImplementedError, match=f"^{name}$"):
            call()

    removal_calls = (
        ("error_code", lambda: removal.error_code(RuntimeError("boom"))),
        ("observe", lambda: removal.observe("lark-main")),
        ("execute", lambda: removal.execute("lark-main", "digest", "op-1", "user:owner", lambda _d: None)),
    )
    for name, call in removal_calls:
        with pytest.raises(NotImplementedError, match=f"^{name}$"):
            call()
