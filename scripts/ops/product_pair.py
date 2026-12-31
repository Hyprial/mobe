"""Site-only readiness hook for the approved pair, never invoked by Actions.

The trusted provisioner calls publish after both disposable workers, their
isolated accounts and the loopback mapping have passed local preflight. Only
a UTC timestamp goes to the repository. It is not permission to use the pair.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from time import time as now

REPO = "Hyprial/mobe"
GROUP = "orgs/Hyprial/actions/runner-groups/5"
FLOW = f"{REPO}/.github/workflows/project-release.yml@refs/heads/dev"
STAMP = "MOBE_PRODUCT_PAIR_READY_AT"
SYSTEMS = {"product-pair-macos": {"osx", "macos"}, "product-pair-linux": {"linux"}}
ERRORS = (
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    OSError,
    subprocess.SubprocessError,
)


def check(group: dict, repos: dict, hosts: dict) -> None:
    if (
        group["id"] != 5
        or group["name"] != "product-pair"
        or group["visibility"] != "selected"
        or group["restricted_to_workflows"] is not True
        or group["selected_workflows"] != [FLOW]
        or repos["total_count"] != 1
        or [r["full_name"] for r in repos["repositories"]] != [REPO]
    ):
        raise ValueError("group permissions")
    if hosts["total_count"] != 2 or len(hosts["runners"]) != 2:
        raise ValueError("expected exactly two hosts")
    seen = set()
    for host in hosts["runners"]:
        if (
            host["status"] != "online"
            or host["busy"] is not False
            or type(host["id"]) is not int
            or host["id"] < 1
            or host.get("ephemeral") is not True
        ):
            raise ValueError("runner unavailable")
        custom = [item for item in host["labels"] if item["type"] != "read-only"]
        if len(custom) != 1 or custom[0]["type"] != "custom":
            raise ValueError("wrong role")
        label = custom[0]["name"]
        if host["os"].lower() not in SYSTEMS.get(label, set()):
            raise ValueError("wrong operating system")
        seen.add(label)
    if seen != set(SYSTEMS) or len({h["id"] for h in hosts["runners"]}) != 2:
        raise ValueError("missing independent roles")


def gh(*args: str) -> str:
    return subprocess.run(
        ["gh", *args],
        capture_output=True,
        check=True,
        text=True,
        timeout=25,
        env={**os.environ, "GH_HOST": "github.com", "GH_PROMPT_DISABLED": "1"},
    ).stdout


def read(suffix: str) -> dict:
    return json.loads(gh("api", GROUP + suffix))


def publish(value: str) -> None:
    gh("variable", "set", STAMP, "--repo", REPO, "--body", value)


def main(argv: list[str]) -> int:
    if any(k in os.environ for k in ("GITHUB_ACTIONS", "RUNNER_TEMP", "RUNNER_NAME")):
        print("Run only in the trusted site provisioner.")
        return 1
    if argv not in ([], ["publish"], ["withdraw"]):
        print("Usage: product_pair.py [publish|withdraw]")
        return 2
    rejected = False
    if argv != ["withdraw"]:
        try:
            check(read(""), read("/repositories"), read("/runners"))
        except ERRORS:
            print(
                "Pair BLOCKED. Check the group restrictions, roles and runner status."
            )
            if not argv:
                return 1
            rejected = True
        if not argv:
            print("Group and runner checks passed. No change made.")
            return 0
    withdraw = rejected or argv == ["withdraw"]
    try:
        publish("off" if withdraw else str(int(now())))
    except ERRORS:
        print("Pair state update failed. Verify the reservation before dispatch.")
        return 1
    print("Pair reservation withdrawn." if withdraw else "Pair readiness published.")
    return int(rejected)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
