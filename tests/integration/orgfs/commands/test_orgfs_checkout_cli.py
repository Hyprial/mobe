# Decision (OrgFS package D4b, 2026-11-25): the CLI is the built app of
# ``mobe.cli.runtime.entry``; ``commands.common.root.app`` holds
# no command until ``build_app`` has run, so a run of this file alone (or an
# xdist worker that collected nothing else) failed with "Could not get a
# command for this Typer instance".
# Decision (S6 slice A4, 2026-12-22): ``test_checkout_cli_end_to_end`` runs on
# python, rust, and both mixed python/rust directions through
# ``open_transport_session``; ``test_checkout_survives_daemon_restart_reconciles``
# never opens a transport session.
from __future__ import annotations
from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from tests.support.runtime._owned_applications import owned_applications as owned_applications
from tests.support.tailnet_daemon import bind_runtime

import os
from pathlib import Path
import time

import pytest
from typer.testing import CliRunner

from mobe.cli.runtime.entry import app
from mobe.core.app.application import DaemonApplication
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.app.daemon_wiring import daemon_dependencies as _deep_module_daemon_dependencies
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    free_endpoint,
    open_transport_session,
    wait_pair_connected,
)


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _isolated_orgfs_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)
    env_home = tmp_path / "home"
    env_home.mkdir(exist_ok=True)
    monkeypatch.setenv("MOBE_HOME", str(env_home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")


@pytest.fixture(autouse=True)
def _restore_checkout_permissions(tmp_path: Path):
    """M9: leave pytest able to remove read-only checkout projections."""

    yield
    for current, directories, files in os.walk(
        tmp_path, topdown=False, followlinks=False
    ):
        current_path = Path(current)
        for name in files:
            path = current_path / name
            if not path.is_symlink():
                path.chmod(0o600)
        for name in directories:
            path = current_path / name
            if not path.is_symlink():
                path.chmod(0o700)
        current_path.chmod(0o700)


def _eventually(action, *, timeout: float = 8.0):
    deadline = time.monotonic() + timeout
    last_error: BaseException | None = None
    while time.monotonic() < deadline:
        try:
            return action()
        except (AssertionError, FileNotFoundError) as exc:
            last_error = exc
            time.sleep(0.05)
    if last_error is not None:
        raise last_error
    raise AssertionError("condition did not become true")


def _application(tmp_path) -> DaemonApplication:
    return DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id="node-a",
        mobe_home=tmp_path / "home",
        owner="owner@example.com",
    **_deep_module_daemon_dependencies())


def _close(application: DaemonApplication) -> None:
    if application._orgfs_runtime is not None:
        application._orgfs_runtime.close()
        application._orgfs_runtime = None
    application._agent_session_domains.close(shutdown_hosts=False)


@pytest.mark.parametrize(
    ("app_impl", "peer_impl"),
    [
        ("python", "python"),
        ("rust", "rust"),
        ("python", "rust"),
        ("rust", "python"),
    ],
    ids=["python-python", "rust-rust", "python-rust", "rust-python"],
)
def test_checkout_cli_end_to_end(
    tmp_path, monkeypatch: pytest.MonkeyPatch, app_impl: str, peer_impl: str
) -> None:
    application = _application(tmp_path)
    runner = CliRunner()
    endpoint = free_endpoint()
    application_transport = open_transport_session(app_impl, listen=(endpoint,))
    try:
        peer_transport = open_transport_session(peer_impl, connect=(endpoint,))
    except BaseException:
        application_transport.close()
        _close(application)
        raise
    wait_pair_connected(application_transport, peer_transport)
    peer = OrgFsRuntime(tmp_path / "peer", node_id="node-peer", author="user:peer", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    monkeypatch.setattr(
        'mobe.cli.commands.common.support._daemon_request',
        lambda method, params=None, **_kwargs: application.dispatch_orgfs(
            method, params or {}
        ),
    )
    try:
        online = {"node-a", "node-peer"}.__contains__
        runtime = application._require_orgfs_runtime()
        device_owners = {"node-a": "user:owner@example.com", "node-peer": "user:peer"}
        runtime.bind_device_owner_hint(device_owners.get)
        peer.bind_device_owner_hint(device_owners.get)
        bind_runtime(runtime, application_transport, supplier_online=online)
        bind_runtime(
            peer, peer_transport,
            supplier_online=online,
            holder_candidates=lambda: ("node-a",),
        )
        created = application.dispatch_orgfs("orgfs.create", {"name": "team"})
        space_id = created["space_id"]
        application.dispatch_orgfs(
            "orgfs.invite", {"spaceId": space_id, "user": "user:peer", "mode": "rw"}
        )
        mesh = runtime._mesh(space_id)
        assert mesh is not None
        mesh.announce()
        peer.facade.join(space_id)
        enabled = runner.invoke(app, ["org", "fs", "space", "checkout", space_id, "--enable", "--json"])
        assert enabled.exit_code == 0, enabled.output
        root = Path(application.state_dir) / "orgfs" / "spaces" / space_id / "checkout"
        remote = peer.facade.write_text(space_id, "remote.md", "from inbound mesh")
        materialized = root / "remote.md"
        _eventually(
            lambda: (
                materialized.read_text(encoding="utf-8") == "from inbound mesh"
                or (_ for _ in ()).throw(AssertionError())
            )
        )
        assert materialized.stat().st_mode & 0o222 == 0
        peer.facade.remove(space_id, f"id:{remote.node_id}")
        _eventually(
            lambda: (
                (not materialized.exists()) or (_ for _ in ()).throw(AssertionError())
            )
        )
        disabled = runner.invoke(
            app, ["org", "fs", "space", "checkout", space_id, "--disable", "--json"]
        )
        assert disabled.exit_code == 0, disabled.output
        assert not root.exists()
    finally:
        peer.close()
        _close(application)
        peer_transport.close()
        application_transport.close()


def test_checkout_survives_daemon_restart_reconciles(tmp_path) -> None:
    state = tmp_path / "state"
    first = OrgFsRuntime(state, node_id="node-a", author="user:owner", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    space = first.facade.create_space("team")
    first.facade.write_text(space.space_id, "current.md", "authoritative")
    result = first.checkout(space.space_id, True)
    root = Path(str(result["path"]))
    first.close()

    os.chmod(root, 0o755)
    stale = root / "stale" / "nested"
    stale.mkdir(parents=True)
    (stale / "file.txt").write_text("stale", encoding="utf-8")
    stale.chmod(0o555)
    stale.parent.chmod(0o555)
    second = OrgFsRuntime(state, node_id="node-a", author="user:owner", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    try:
        assert (root / "current.md").read_text(encoding="utf-8") == "authoritative"
        assert not (root / "stale").exists()
        status = root / ".orgfs-checkout.json"
        assert status.is_file()
    finally:
        second.checkout(space.space_id, False)
        second.close()
