"""``mobe daemon upgrade`` prints a short conclusion; ``--json`` keeps the detail.

Issue #1454 (F12, F15): a successful upgrade used to print about 80 generic
lines, among them a ``gui: GUI_UNAVAILABLE`` block left by the retired paired
GUI payload (KP-414).  The retired step is gone and the human view is a summary.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.shell.cli.installation.restart.support import _fake_upgrade
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.upgrade.commands import render_upgrade_summary
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)


def _upgraded(**overrides: object) -> dict[str, object]:
    result: dict[str, object] = {
        "ok": True,
        "upgraded": True,
        "track": "internal",
        "installedVersion": "0.5.6.2",
        "resolvedVersion": "0.5.6.3",
        "resolvedSha256": "e" * 64,
        "restartRequired": False,
        "restart": {
            "attempted": True,
            "restarted": True,
            "confirmed": True,
            "after": {"pid": 2, "epoch": "new", "version": "0.5.6.3"},
        },
        "selfCheck": {"ok": True},
        "upgradeSteps": {"steps": [], "pending": []},
    }
    result.update(overrides)
    return result


def test_json_result_no_longer_carries_the_retired_gui_block(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_upgrade(monkeypatch, tmp_path)

    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["upgraded"] is True
    assert "gui" not in payload
    assert payload["resolvedSha256"]
    assert not (tmp_path / "home" / "apps").exists()


def test_human_output_is_a_short_conclusion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_upgrade(monkeypatch, tmp_path)

    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade"])

    assert result.exit_code == 0, result.output
    lines = result.stdout.strip().splitlines()
    assert lines[0] == "Upgraded mobe 0.4.0.dev1 -> 0.4.0.dev2 (track nightly)."
    assert len(lines) <= 6, result.stdout
    assert "GUI_UNAVAILABLE" not in result.stdout
    assert "sha256" not in result.stdout.lower()
    assert "resolvedWheel" not in result.stdout
    assert "mobe daemon upgrade --json" in result.stdout


def test_confirmed_restart_reads_as_restarted() -> None:
    text = render_upgrade_summary(_upgraded())

    assert text.splitlines() == [
        "Upgraded mobe 0.5.6.2 -> 0.5.6.3 (track internal).",
        "Background service restarted on 0.5.6.3.",
        "Details: mobe daemon upgrade --json",
    ]


def test_unconfirmed_restart_is_not_reported_as_done() -> None:
    text = render_upgrade_summary(
        _upgraded(
            restart={
                "attempted": True,
                "restarted": True,
                "confirmed": False,
                "after": {"version": "0.5.6.3"},
                "followUp": {"outcome": "still-starting", "pendingConnectors": 2},
            }
        )
    )

    assert "Background service restarted on 0.5.6.3." not in text
    assert (
        "Background service restarted on 0.5.6.3 and is still starting "
        "(2 connectors not back yet); check with: mobe daemon status"
    ) in text


def test_failed_self_check_and_pending_steps_are_named() -> None:
    text = render_upgrade_summary(
        _upgraded(
            selfCheck={"ok": False, "detail": "`mobe version` printed non-JSON"},
            upgradeSteps={"steps": [], "pending": ["org-membership-v1"]},
        )
    )

    assert "Self-check failed: `mobe version` printed non-JSON" in text
    assert (
        "Upgrade steps still pending: org-membership-v1; run: mobe doctor --fix" in text
    )


@pytest.mark.parametrize(
    ("restart", "restart_required", "expected"),
    (
        (
            {"attempted": False, "awaitingConfirmation": True,
             "reason": "installed; the daemon restarts onto it when no agent turn is open"},
            True,
            "Background service: installed; the daemon restarts onto it when no agent turn is open.",
        ),
        (
            {"attempted": False, "reason": "restart disabled by --no-restart"},
            True,
            "Background service still runs the previous version; restart it with: mobe daemon restart",
        ),
        (
            {"attempted": False, "reason": "daemon was not running; restart skipped"},
            False,
            "Background service: daemon was not running; restart skipped.",
        ),
    ),
)
def test_restart_outcomes_without_a_restart(
    restart: dict[str, object], restart_required: bool, expected: str
) -> None:
    text = render_upgrade_summary(
        _upgraded(restart=restart, restartRequired=restart_required)
    )

    assert expected in text.splitlines()


def test_no_op_and_declined_downgrade() -> None:
    current = render_upgrade_summary(
        {"ok": True, "upgraded": False, "track": "stable", "installedVersion": "0.5.6.3",
         "reason": "already at the track's wheel", "restart": {"attempted": False}}
    )
    declined = render_upgrade_summary(
        {"ok": True, "upgraded": False, "declinedDowngrade": True, "track": "stable",
         "installedVersion": "0.5.6.3", "reason": "track stable offers 0.5.6.1, older",
         "restart": {"attempted": False}}
    )

    assert current.splitlines()[0] == "mobe 0.5.6.3 is already up to date (track stable)."
    assert declined.splitlines()[0] == "Not upgraded: track stable offers 0.5.6.1, older."
