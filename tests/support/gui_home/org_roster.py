"""Seed an existing directory member for the isolated GUI roster acceptance.

The running daemon refuses OrgFS membership writes against org directories.
Seed a pre-existing directory row offline under the daemon ownership fence;
leave the network uninitialized so removal preview exercises a real refusal.
This fixture neither issues an invitation nor runs a replacement request path.
"""

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
from argparse import ArgumentParser
from pathlib import Path

from mobe.kernel import DaemonStateOwnershipFence
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.runtime import (
    OrgFsRuntime,
)
from mobe.identity import read_device_record

from .prepare import (
    MARKER_FILENAME,
    ReadyHomeError,
    _require_network_isolated,
    _validate_isolated_directory,
)


def seed_roster(root: Path, space_id: str, account: str) -> None:
    _require_network_isolated()
    home = _validate_isolated_directory(root / "home", label="home")
    state = _validate_isolated_directory(root / "state", label="state")
    marker = home / MARKER_FILENAME
    if marker.is_symlink() or not marker.is_file() or not account.endswith("@example.invalid"):
        raise ReadyHomeError("a prepared test home and synthetic account are required")
    record = read_device_record(home)
    if record is None:
        raise ReadyHomeError("the test home has no device record")
    owner = record.owner.removeprefix("user:")
    if marker.read_text(encoding="utf-8") != f"test-ready-home\nowner={owner}\nnode_id={record.device_id}\n":
        raise ReadyHomeError("the device record does not match the test home marker")
    with DaemonStateOwnershipFence.acquire(state):
        runtime = OrgFsRuntime(state, node_id=record.device_id, author=f"user:{owner}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
        try:
            runtime.facade.invite(space_id, f"user:{account}", mode="rw")
        finally:
            runtime.close()


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("space_id")
    parser.add_argument("account")
    args = parser.parse_args()
    seed_roster(args.root, args.space_id, args.account)
