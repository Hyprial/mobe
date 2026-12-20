"""Exercise the daemon application description exchange with two real Tailcat sidecars.

A loopback labrelay carries the description exchange. OrgFS uses real file stores
and its isolated test mesh for roster replication. Run with the test extra installed.
"""

from __future__ import annotations

import argparse
import json
import os
import select
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from mobe.core.app.application import DaemonApplication
from uuid import uuid4
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_create
from mobe.core.edge.adapters.storage.replicated_spaces.interface import OrgFsError
from mobe.core.edge.services.forwarding import ForwardingSidecarError
from mobe.core.runtime.ports import SpaceAdmissionSnapshot
from mobe.core.edge.adapters.transport.network.interface import ensure_device_key
from mobe.identity import HomeBinding, address_path, device_key_path, write_settings_identity
from mobe.kernel import FORWARDING_COMMAND_ENV, FORWARDING_UP_ENV
from mobe.core.edge.services.forwarding.policy import FORWARD_PROTOCOL_VERSION

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _daemon_runner import E2E_TEST_ISSUER, paired_user_id  # noqa: E402
from tests.daemon.orgfs.mesh.replication.state_support import StatePeers  # noqa: E402


def _close_app(app):
    app._orgfs_runtime = None
    app._close()
    app._close_home_lease()


def _app(stack, root, binary, derp, peer):
    home = root / peer.node_id
    home.mkdir(mode=0o700)
    key = device_key_path(home)
    key.parent.mkdir(parents=True, mode=0o700)
    owner = peer.author.removeprefix("user:")
    user_id = paired_user_id(owner)
    write_settings_identity(owner, mode="oidc", issuer=E2E_TEST_ISSUER, user_id=user_id,
                            home_account=HomeBinding(E2E_TEST_ISSUER, user_id, owner), environ={}, mobe_home=home)
    env = {"MOBE_TAILCAT_BINARY": str(binary)}
    ensure_device_key(home, owner=owner, device_id=peer.node_id, name=peer.node_id, environ=env)
    up = {
        "v": FORWARD_PROTOCOL_VERSION, "op": "up", "keyFile": str(key),
        "membershipStore": str(home / "membership.json"), "owner": owner,
        "deviceId": peer.node_id, "controlPort": 7448, "addressFile": str(address_path(home)),
        "inboundTarget": "unix:" + str(home / "absent.sock"), "peerPort": 7447, "slots": [], "derp": derp,
    }
    app = DaemonApplication(
        state_dir=home / "state", socket_path=home / "daemon.sock", mobe_home=home,
        node_id=peer.node_id, forwarding_environment=env | {
            FORWARDING_COMMAND_ENV: json.dumps([str(binary), "forward"]),
            FORWARDING_UP_ENV: json.dumps(up),
        }, **daemon_dependencies(),
    )
    app._orgfs_runtime = peer.runtime
    stack.callback(_close_app, app)
    return app


def _refused(expected, fn):
    try:
        fn()
    except (ForwardingSidecarError, OrgFsError) as error:
        assert error.code in expected, (expected, error.code, str(error))
        return error.code
    raise AssertionError(f"expected a refusal in {expected}")


def _exercise(owner_app, member_app, owner, member):
    directory_id = ipc_org_create(owner_app, {"name": "Description", "spaceId": str(uuid4())})["spaceId"]
    acl_id = owner.fs.space_meta(directory_id)["aclSpaceId"]
    member_app._start_forwarding_supervisor()
    owner_request = owner_app._forwarding_supervisor.membership_request
    member_request = member_app._forwarding_supervisor.membership_request
    params = {"tailnetId": directory_id, "spaceId": directory_id}
    outcomes = {
        "unregisteredDevice": _refused({"MEMBERSHIP_NOT_INITIALIZED"}, lambda: member_request("org-admission-fetch", params)),
    }
    invite = owner_request("invite-create", {
        "operationId": "invite-member", "tailnetId": directory_id,
        "spaceId": directory_id, "expiresAtMs": int(time.time() * 1000) + 60_000,
    })["invite"]
    member_request("invite-redeem", {"operationId": "redeem-member", "invite": invite})

    for space_id, mode in ((directory_id, "rw"), (acl_id, "ro")):
        assert any(row.user == member.author and row.mode == mode for row in owner.fs.members(space_id))
        owner.sync(space_id)
        member.fs.join(space_id)
        assert member.fs.read_space_members(space_id) == owner.fs.read_space_members(space_id)

    outcomes["noDescription"] = _refused({"unavailable"}, lambda: member_app.refresh_org_admission(directory_id, directory_id))
    assert member.fs.read_admission_snapshot(directory_id) is None
    installed = {}
    for space_id in (directory_id, acl_id):
        roster = owner.fs.read_space_members(space_id)
        first = SpaceAdmissionSnapshot(space_id, owner.author, 1, roster.revision, ((owner.author, "rw"), (member.author, "ro")))
        owner.fs.install_admission_snapshot(space_id, first, expected_version=None)
        assert member_app.refresh_org_admission(directory_id, space_id) == first
        assert member.fs.read_admission_snapshot(space_id) == first
        installed[space_id] = first

    first = installed[directory_id]
    outcomes["equalVersion"] = _refused({"stale-write"}, lambda: member_app.refresh_org_admission(directory_id, directory_id))
    outcomes["wrongBinding"] = _refused({"unknown-space"}, lambda: member_app.refresh_org_admission(acl_id, directory_id))
    outcomes["unboundSpace"] = _refused({"AUTHORITY_UNREACHABLE"}, lambda: member_request(
        "org-admission-fetch", params | {"spaceId": "unbound-space"},
    ))
    assert member.fs.read_admission_snapshot(directory_id) == first
    second = replace(first, version=2)
    owner.fs.install_admission_snapshot(directory_id, second, expected_version=1)
    owner_controller = owner_app._forwarding_supervisor.endpoints().controller._controller
    committed = owner_app._serve_org_admission(directory_id, directory_id, member.author.removeprefix("user:"))
    owner_controller.set_admission_description_source(lambda *_: committed | {"digest": "0" * 64})
    try:
        outcomes["badDigest"] = _refused({"invalid-argument"}, lambda: member_app.refresh_org_admission(directory_id, directory_id))
    finally:
        owner_controller.set_admission_description_source(owner_app._serve_org_admission)
    assert member.fs.read_admission_snapshot(directory_id) == first
    assert member_app.refresh_org_admission(directory_id, directory_id) == second
    member.reopen()
    member_app._orgfs_runtime = member.runtime
    assert member.fs.read_admission_snapshot(directory_id) == second
    assert member.fs.read_admission_snapshot(acl_id) == installed[acl_id]

    table = owner_request("membership-status", {"tailnetId": directory_id})["tailnets"][0]
    owner_request("member-revoke", {
        "operationId": "revoke-member", "tailnetId": directory_id, "deviceIds": [member.node_id],
        "expectedRevision": table["revision"], "confirmed": True, "reason": "isolated-test",
    })
    outcomes["revokedDevice"] = _refused({"MEMBER_REVOKED"}, lambda: member_request("org-admission-fetch", params))
    assert member.fs.read_admission_snapshot(directory_id) == second
    return {"result": "PASS", "directoryVersion": second.version, "aclVersion": 1, "reopened": True, "refusals": outcomes}


def run(binary, relay_binary):
    with tempfile.TemporaryDirectory(prefix="mobe-admission-description-") as directory, ExitStack() as stack:
        root = Path(directory)
        env = {
            "PATH": os.environ["PATH"], "HOME": directory, "MOBE_HOME": directory,
            "XDG_CONFIG_HOME": str(root / "config"), "XDG_DATA_HOME": str(root / "data"),
            "XDG_CACHE_HOME": str(root / "cache"), "NO_PROXY": "localhost,127.0.0.1,::1",
            "MOBE_NETWORK_ISOLATED": "1", "MOBE_PEER_DISCOVERY": "0",
        }
        if "MOBE_ACTOR_BACKEND" in os.environ:
            env["MOBE_ACTOR_BACKEND"] = os.environ["MOBE_ACTOR_BACKEND"]
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        relay = subprocess.Popen([str(relay_binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
        stack.callback(relay.stdout.close)
        stack.callback(relay.stdin.close)

        def stop_relay():
            relay.terminate()
            try:
                relay.wait(timeout=10)
            except subprocess.TimeoutExpired:
                relay.kill()
                relay.wait(timeout=5)

        stack.callback(stop_relay)
        if not select.select([relay.stdout], [], [], 10)[0]:
            raise TimeoutError("labrelay did not publish its loopback address")
        derp = json.loads(relay.stdout.readline())["derp"]
        peers = StatePeers(root / "orgfs")
        stack.callback(peers.close)
        owner = peers.add("test-owner", "user:owner")
        member = peers.add("test-member", "user:member")
        return _exercise(_app(stack, root, binary, derp, owner), _app(stack, root, binary, derp, member), owner, member)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--relay", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.binary.resolve(), args.relay.resolve()), sort_keys=True))
