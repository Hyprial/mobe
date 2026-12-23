"""Runtime conformance for the organization application port."""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.edge.api.interface import OrgPort
from tests.support.application_port.organization import FakeOrgPort


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("_ipc_org_fetch", "fetch_org_context"),
        ("_ipc_org_publish", "publish_org_context"),
        ("_ipc_hosts", "list_hosts"),
        ("_ipc_top_snapshot", "read_top_snapshot"),
        ("_ipc_top_inspect", "inspect_top_snapshot"),
        ("_handle_orgfs", "dispatch_orgfs"),
    ],
)
def test_org_port_methods_replace_private_names(old: str, new: str) -> None:
    assert callable(getattr(DaemonApplication, new))
    assert not hasattr(DaemonApplication, old)


def test_org_port_is_satisfied_by_application_and_fake(tmp_path: Path) -> None:
    app = DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id="node-org-port",
        mobe_home=tmp_path,
        owner="owner",
        **daemon_dependencies(),
    )
    try:
        assert isinstance(app, OrgPort)
        assert isinstance(FakeOrgPort(), OrgPort)
    finally:
        app._close()
        app._close_home_lease()
