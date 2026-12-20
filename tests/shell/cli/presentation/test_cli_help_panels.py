"""Top-level ``mobe --help`` groups every command and lists one plain sentence.

#1454 F7, decision d-cli-first-run option A (owner 2026-12-20).
"""

from __future__ import annotations

import re

from typer.testing import CliRunner

from mobe.cli.help_panels import ADVANCED, EVERYDAY, GETTING_STARTED, TOP_LEVEL_HELP
from mobe.cli.inventory import registered_top_level
from mobe.cli.runtime import entry as cli


def test_every_visible_top_level_command_has_exactly_one_group() -> None:
    visible = {item.name for item in registered_top_level(cli.app) if not item.hidden}

    assert visible == set(TOP_LEVEL_HELP)


def test_root_help_lists_the_groups_in_order_with_the_plain_sentences() -> None:
    result = CliRunner().invoke(cli.app, ["--help"])

    assert result.exit_code == 0, result.output
    text = result.output
    positions = [text.index(f"─ {panel} ") for panel in (GETTING_STARTED, EVERYDAY, ADVANCED)]
    assert positions == sorted(positions)
    for name, (_panel, sentence) in TOP_LEVEL_HELP.items():
        assert re.search(rf"│ {re.escape(name)} +{re.escape(sentence)}", text), name
    for jargon in ("PAC graphs", "adoption record", "orgfs publish marker", "MOBE_HOME itself"):
        assert jargon not in text


def test_a_command_keeps_its_full_help_text() -> None:
    result = CliRunner().invoke(cli.app, ["doctor", "--help"])

    assert result.exit_code == 0, result.output
    assert "--fix" in result.output
    assert "reruns pending upgrade steps" in result.output
