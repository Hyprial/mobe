"""Isolated local owner admission for the notification journeys.

The issuer and peer are controlled inputs. Use the installed daemon's
admission callback under the state ownership fence, without a live writer.
It commits the roster and emits the notice. No external join is simulated
by editing the inbox or answering browser requests.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
from uuid import UUID, uuid4

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.netendpoints.org_admission import admit_org_member
from mobe.core.app.composition.cells import close_cell_runtime
from mobe.core.app.daemon_wiring import daemon_dependencies, usage_factory
from mobe.identity import read_device_record
from mobe.kernel import DaemonStateOwnershipFence

from .prepare import (
    MARKER_FILENAME,
    _require_network_isolated,
    _validate_isolated_directory,
)


def populate(root: Path, spaces: list[UUID]) -> None:
    _require_network_isolated()
    home = _validate_isolated_directory(root / "home", label="home")
    state = _validate_isolated_directory(root / "state", label="state")
    record = read_device_record(home)
    marker = home / MARKER_FILENAME
    if not record or marker.is_symlink() or not 1 <= len(spaces) <= 30:
        raise ValueError("expected a prepared test home and bounded admissions")
    owner = record.owner.removeprefix("user:")
    if marker.read_text() != f"test-ready-home\nowner={owner}\nnode_id={record.device_id}\n":
        raise ValueError("unexpected test owner")
    with DaemonStateOwnershipFence.acquire(state):
        app = DaemonApplication.from_environment(
            state_dir=state, socket_path=state / "daemon.sock",
            usage_factory=usage_factory, **daemon_dependencies(),
        )
        try:
            if not app.network_isolated or app.mobe_home.resolve() != home or app.owner != owner:
                raise ValueError("wrong test environment")
            for i, space in enumerate(spaces):
                peer = "nodekey:" + hashlib.sha256(uuid4().bytes).hexdigest()
                failure = admit_org_member(
                    app, tailnet_id=str(space), space_id=str(space),
                    invite_id=uuid4().hex, generation="test-join",
                    owner=f"visitor-{i}@example.invalid", device_id=uuid4().hex, peer=peer,
                )
                if failure:
                    raise AssertionError(f"admission declined: {failure}")
        finally:
            close_cell_runtime(app)
            if app._orgfs_runtime is not None:
                app._orgfs_runtime.facade.close_effects()
            app._actor_hosts.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("spaces", nargs="+", type=UUID)
    args = parser.parse_args()
    populate(args.root, args.spaces)
