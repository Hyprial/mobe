"""The upgrade check picks the old CLI's own options and compares old rows exactly."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from contract.e2e._upgrade_continuity import inbox, installation

DRIVER_URI = "agent:host-owner:host-node:a.driver"


@pytest.mark.parametrize("help_text,expected", [("--summary TEXT", ["--summary", "hello"]), ("legacy send help", [])])
def test_old_send_summary_option_matches_help(help_text: str, expected: list[str]) -> None:
    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert argv[1:] == ["message", "send", "--help"]
        assert kwargs["timeout"] == 30
        return subprocess.CompletedProcess(argv, 0, help_text, "")

    assert installation.message_summary_args(
        {"subprocess": type("Processes", (), {"run": staticmethod(run)})},
        Path("/tmp/hr-upgrade-summary/bin/mobe"), {}, "hello",
    ) == expected


def test_summary_probe_failure_does_not_silently_choose_legacy() -> None:
    calls = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv[1:])
        return subprocess.CompletedProcess(argv, 2, "", "bad help")

    with pytest.raises(AssertionError, match="message send help failed"):
        installation.message_summary_args(
            {"subprocess": type("Processes", (), {"run": staticmethod(run)})},
            Path("/tmp/hr-upgrade-summary/bin/mobe"), {}, "hello",
        )
    assert calls == [["message", "send", "--help"]]


@pytest.mark.parametrize("help_text,expected", [("--summary TEXT", ["--summary", "hello"]), ("Usage: mobe send", [])])
def test_pre_grouping_cli_uses_its_real_top_level_send_help(
    help_text: str, expected: list[str],
) -> None:
    calls = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv[1:])
        if argv[1:] == ["message", "send", "--help"]:
            return subprocess.CompletedProcess(argv, 2, "", "No such command 'message'.")
        assert argv[1:] == ["send", "--help"]
        return subprocess.CompletedProcess(argv, 0, help_text, "")

    assert installation.message_summary_args(
        {"subprocess": type("Processes", (), {"run": staticmethod(run)})},
        Path("/tmp/hr-upgrade-summary/bin/mobe"), {}, "hello",
    ) == expected
    assert calls == [["message", "send", "--help"], ["send", "--help"]]


@pytest.mark.parametrize("help_text,expected", [
    ("--service / --no-service", ["init", "--no-service", "--json"]),
    ("--listen TEXT --json", ["init", "--json"]),
])
def test_init_avoids_service_registration_when_the_installed_cli_supports_it(
    help_text: str, expected: list[str],
) -> None:
    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert argv[1:] == ["init", "--help"]
        assert kwargs["timeout"] == 30
        return subprocess.CompletedProcess(argv, 0, help_text, "")

    assert installation.init_command(
        {"subprocess": type("Processes", (), {"run": staticmethod(run)})},
        Path("/tmp/hr-upgrade-summary/bin/mobe"), {},
    ) == expected


def test_failed_init_help_does_not_assume_a_legacy_safe_surface() -> None:
    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, "", "nested import failed")

    with pytest.raises(AssertionError, match="init help failed"):
        installation.init_command(
            {"subprocess": type("Processes", (), {"run": staticmethod(run)})},
            Path("/tmp/hr-upgrade-summary/bin/mobe"), {},
        )


ORIGIN = {"via": "operator", "onBehalfOf": DRIVER_URI}
OLD_ROWS = [
    {"messageId": "m1", "kind": "message", "message": "first"},
    {"messageId": "m2", "kind": "message", "message": "second", "origin": ORIGIN},
]


def _check(rows: list[dict[str, Any]]) -> None:
    def ipc(state: Path, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert (method, params) == ("message.query", {"actor": DRIVER_URI, "view": "inbox"})
        return {"entries": rows}

    inbox.assert_legacy_rows(
        {"ipc": ipc}, Path("/tmp/hr-upgrade-summary/state"), DRIVER_URI, {"m1": "first", "m2": "second"},
        written_for={"m2": DRIVER_URI},
    )


def test_old_rows_are_looked_at_without_fetching_them() -> None:
    _check([{"messageId": "n1", "kind": "notice", "message": "a notice"}, *OLD_ROWS])


@pytest.mark.parametrize("rows,words", [
    (OLD_ROWS[::-1], "waiting messages"),
    (OLD_ROWS[:1], "waiting messages"),
    ([*OLD_ROWS, OLD_ROWS[1]], "waiting messages"),
    ([{**OLD_ROWS[0], "message": "changed"}, OLD_ROWS[1]], "body mismatch"),
    ([OLD_ROWS[0], {**OLD_ROWS[1], "origin": {"via": "operator"}}], "origin"),
    ([OLD_ROWS[0], {**OLD_ROWS[1], "origin": None}], "origin"),
], ids=["order", "lost", "twice", "body", "origin-changed", "origin-lost"])
def test_a_changed_old_row_is_reported(rows: list[dict[str, Any]], words: str) -> None:
    with pytest.raises(AssertionError, match=words):
        _check(rows)


@pytest.mark.parametrize("help_text,expected", [
    ("--on-behalf-of TEXT", ["--from", "user:op", "--on-behalf-of", DRIVER_URI]), ("--from TEXT", ["--from", DRIVER_URI]),
])
def test_the_old_cli_writes_in_an_agents_name_only_where_it_can(help_text: str, expected: list[str]) -> None:
    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, help_text, "")

    assert installation.message_operator_args(
        {"subprocess": type("Processes", (), {"run": staticmethod(run)})},
        Path("/tmp/hr-upgrade-summary/bin/mobe"), {}, "op", DRIVER_URI,
    ) == expected
