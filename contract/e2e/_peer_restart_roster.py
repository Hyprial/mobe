"""E2E-024's physical peer ordering within the shared protocol-v8 fixture."""

from collections.abc import Callable

import json

from mobe.identity import directory_device_path


def local_member(factory: Callable[..., dict], owner: str, device_id: str,
                 address: str, *, local: bool = False) -> dict:
    is_a = device_id.startswith("orgfs-redial-a")
    member = factory(owner, device_id, address, local=local or is_a)
    if not is_a:
        member["masterPublic"] = "nodekey:" + "ff" * 32
    return member


def verify_device(daemon, space_id: str, member: dict, address: str) -> None:
    """Verify the daemon's atomic publication, independent of the proxy's roster endpoint."""
    path = directory_device_path(member["owner"], member["deviceId"])
    document = daemon.command("org", "fs", "read", space_id, path, "--json")
    record = json.loads(document["text"])
    expected = {
        "deviceId": member["deviceId"], "owner": member["owner"],
        "serverPublic": member["serverPublic"], "clientPublic": member["masterPublic"],
        "address": address, "keyGeneration": 1,
    }
    for field, value in expected.items():
        if record.get(field) != value:
            raise AssertionError(f"published directory field mismatch: {field}")
