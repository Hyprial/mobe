# Decisions (provider-magpie line, C3, 2026-12-08):
# - The committed CLI records (contract/cli/surface.json, docs/reference/
#   cli-command-inventory.json and the post-install surface) must show the
#   top-level `mobe provider` family and none of the entries C1 and C2 retired:
#   `mobe user provider`, `--api-key-stdin`, and the `workerProxy.*` keys of
#   `mobe config set` (owner 2026-11-26 items 3 and 13, 2026-11-27 item 21).
# - The live CLI is compared with surface.json by test_cli_surface_snapshot.py
#   and with the inventory by check_cli_help_inventory.py, so this file reads
#   the committed records only and pins what they must and must not contain.
# - `mobe agent provider` and `mobe agent secret provider-write` are not
#   asserted absent: they leave with the agent.provider.* retirement, whose
#   scope the owner ruled on 2026-12-08 and which lands after the remaining
#   open questions of that plan are settled.
"""The CLI records carry the top-level provider family and no retired entry."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SURFACE = ROOT / "contract/cli/surface.json"
INVENTORY = ROOT / "docs/reference/cli-command-inventory.json"
POST_INSTALL = (
    ROOT / "tests/shell/cli/installation/restart/post_install/post_install_surface.json"
)
PROVIDER_PATHS = {
    "mobe provider",
    "mobe provider disable",
    "mobe provider enable",
    "mobe provider list",
    "mobe provider login",
    "mobe provider logout",
}
RETIRED_FAMILY = "mobe user provider"
RETIRED_FLAG = "--api-key-stdin"
RETIRED_SETTING = "workerProxy"


def _surface() -> list[dict]:
    return json.loads(SURFACE.read_text(encoding="utf-8"))["commands"]


def _inventory() -> list[dict]:
    return json.loads(INVENTORY.read_text(encoding="utf-8"))["commands"]


def _inventory_path(entry: dict) -> str:
    return f"mobe {entry['path']}"


def _surface_flags(entry: dict) -> set[str]:
    return {flag for option in entry["options"] for flag in option["flags"]}


def _inventory_flags(entry: dict) -> set[str]:
    return {flag for param in entry["params"] for flag in param["opts"]}


def test_the_provider_family_is_top_level_in_both_records() -> None:
    surface = {entry["path"] for entry in _surface()}
    inventory = {_inventory_path(entry) for entry in _inventory()}

    assert {path for path in surface if path.startswith("mobe provider")} == PROVIDER_PATHS
    assert {path for path in inventory if path.startswith("mobe provider")} == PROVIDER_PATHS


def test_provider_login_reads_keys_from_stdin_or_a_subscription() -> None:
    surface = {entry["path"]: entry for entry in _surface()}
    inventory = {_inventory_path(entry): entry for entry in _inventory()}

    for flags in (
        _surface_flags(surface["mobe provider login"]),
        _inventory_flags(inventory["mobe provider login"]),
    ):
        assert {"--stdin", "--subscription"} <= flags
        assert RETIRED_FLAG not in flags


def test_the_post_install_surface_records_the_provider_commands() -> None:
    modules = json.dumps(json.loads(POST_INSTALL.read_text(encoding="utf-8")))

    assert '"mobe.cli.commands.provider.commands' in modules
    assert "mobe.cli.commands.user.provider" not in modules


def test_no_record_keeps_a_retired_entry() -> None:
    for entry in _surface():
        assert not entry["path"].startswith(RETIRED_FAMILY), entry["path"]
        assert RETIRED_FLAG not in _surface_flags(entry), entry["path"]
        assert RETIRED_SETTING not in json.dumps(entry), entry["path"]
    for entry in _inventory():
        assert not _inventory_path(entry).startswith(RETIRED_FAMILY), entry["path"]
        assert RETIRED_FLAG not in _inventory_flags(entry), entry["path"]
        assert RETIRED_SETTING not in json.dumps(entry), entry["path"]
