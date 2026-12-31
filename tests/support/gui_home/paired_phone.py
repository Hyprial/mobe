"""Create an isolated desktop test home with one synthetic phone binding.

Run before the daemon starts. The installed product handles the pairing
state transitions. No phone, network listener or forwarding service is used.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from secrets import token_hex

from mobe.core.edge.api import open_mobile_access_store
from mobe.core.edge.api.request_catalog.mobile import derive_target_host
from mobe.kernel import DaemonStateOwnershipFence

from .prepare import prepare_ready_home


def prepare(root: Path, owner: str, user_id: str, phone: str) -> None:
    ready = prepare_ready_home(
        root / "home", owner=owner, user_id=user_id, state_dir=root / "state",
    )
    uid = "u." + ready.user_id
    client = "nodekey:" + token_hex(32)
    target = derive_target_host(uid, "nodekey:" + token_hex(32))
    with DaemonStateOwnershipFence.acquire(ready.state_dir):
        path = ready.state_dir / "mobile-access.json"
        if path.exists() or path.is_symlink():
            raise ValueError("expected a fresh desktop test state")
        store = open_mobile_access_store(path)
        store.bump_generation()
        pairing = store.create(owner_uid=uid, target_host=target)
        request = dict(
            target_host=target, expected_target_host=target, secret=pairing.secret,
            client_public=client, tunnel_public=client,
        )
        store.handle_pair_request(**request, installation_name=phone)
        store.confirm(owner_uid=uid, client_public=client)
        if store.handle_pair_status(**request).status != "confirmed":
            raise RuntimeError("phone fixture did not finish pairing")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("owner")
    parser.add_argument("user_id")
    parser.add_argument("phone")
    args = parser.parse_args()
    prepare(args.root, args.owner, args.user_id, args.phone)
