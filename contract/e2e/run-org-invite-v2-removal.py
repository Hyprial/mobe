"""Issue an unredeemed v2 invitation, upgrade its isolated authority and remove the seat."""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from mobe.core.domain.cells.kinds.org.network.policy import roles_from_space

sys.path.insert(0, str(Path(__file__).resolve().parent))
lab = importlib.import_module("run-tailcat-org-invite-join")
ORG = "group-migration"
OWNER = "alice"
RECIPIENT = "pending"


def read_seat(daemon, created):
    spaces = {}
    for field in ("spaceId", "aclSpaceId"):
        space = created[field]
        response = lab._org_request(daemon, "orgfs.members", {"spaceId": space})
        spaces[space] = [SimpleNamespace(**row) for row in response["members"]]
    directory, acl = created["spaceId"], created["aclSpaceId"]
    roles = roles_from_space(SimpleNamespace(members=spaces.__getitem__), directory, OWNER, member_modes=("rw",))
    modes = [[row.mode for row in spaces[space] if row.user == f"user:{RECIPIENT}"] for space in (directory, acl)]
    return {"directory": modes[0], "acl": modes[1], "role": roles.get(RECIPIENT)}


def run(args):
    relay, derp = lab._start_labrelay(str(args.relay.resolve()))
    try:
        with lab.scenario_tempdir("v2rm", directory=lab.short_temp_root()) as root:
            listen = lab.free_tcp_endpoint()
            daemon = lab.IsolatedDaemon(args.legacy_cli.resolve(), root / "a", "a", listen=listen, tailcat_forwarding=True)
            lab._configure_tailcat(daemon, owner=OWNER, listen=listen, binary=str(args.legacy_sidecar.resolve()), derp=derp)
            daemon.env.update(HOME=str(root), XDG_CONFIG_HOME=str(root / "config"), XDG_CACHE_HOME=str(root / "cache"),
                              XDG_STATE_HOME=str(root / "state"), PYTHONDONTWRITEBYTECODE="1")
            daemon.env.pop("PYTHONPATH", None)
            if args.legacy_src:
                daemon.env["PYTHONPATH"] = str(args.legacy_src.resolve())
            try:
                daemon.start()
                lab._wait("legacy address", lambda: lab._read_address(daemon), lambda value: isinstance(value, str),
                          timeout=lab.ADDRESS_WAIT_SECONDS)
                created = lab._org_request(daemon, "org.create", {"org": ORG})
                invitation = lab._org_request(daemon, "org.invite", {"org": ORG, "user": RECIPIENT})
                if not invitation["link"].startswith("mobe://join#v2."):
                    raise AssertionError("legacy authority must issue a v2 invitation")
                before = read_seat(daemon, created)
                assert before == {"directory": ["rw"], "acl": ["ro"], "role": "member"}, before
                daemon.stop()
                daemon.wait_stopped()
                daemon.executable = args.cli.resolve()
                daemon.env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")
                daemon.env[lab.TAILCAT_BINARY_ENV] = str(args.sidecar.resolve())
                daemon.start()
                assert read_seat(daemon, created) == before
                params = {"org": ORG, "user": RECIPIENT}
                preview = lab._org_request(daemon, "org.remove", params)
                assert preview["deviceIds"] == []
                done = lab._org_request(daemon, "org.remove", params | {
                    "deviceIds": [], "operationId": preview["operationId"], "confirmed": True,
                })
                assert done["phase"] == "complete"
                after = read_seat(daemon, created)
                assert after == {"directory": [], "acl": [], "role": None}, after
                return {"result": "PASS", "before": before, "after": after, "deviceIds": []}
            finally:
                daemon.stop()
                daemon.wait_stopped()
    finally:
        lab._stop_labrelay(relay)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("legacy-cli", "legacy-sidecar", "cli", "sidecar", "relay"):
        parser.add_argument(f"--{flag}", type=Path, required=True)
    parser.add_argument("--legacy-src", type=Path, help="Source directory when running the v2 CLI from a checkout")
    print(json.dumps(run(parser.parse_args()), sort_keys=True))
