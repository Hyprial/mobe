"""The handoff request exists as a declaration only; nothing offers it yet.

Delete this file in the change that registers the request.
"""

from __future__ import annotations

from pathlib import Path

from mobe.core.app.application import DaemonApplication
from mobe.core.app.runtime.cell_results import handoff
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.edge.api.request_catalog.message.handoff import HANDOFF_REFUSALS, HANDOFF_SPEC

ROOT = Path(__file__).resolve().parents[4]
OFFERS = (
    "src/mobe/core/edge/api/mcp",
    "src/mobe/core/edge/adapters/harness/pi/resources",
    "src/mobe/cli",
    "src/mobe/skills",
    "skills/mobe",
    "contract/daemon-request",
)


def test_no_registry_serves_the_request() -> None:
    assert HANDOFF_SPEC.name == handoff.HANDOFF_METHOD
    assert HANDOFF_SPEC.name not in METHOD_REGISTRY
    assert not hasattr(DaemonApplication, "hand_off_cell_work")


def test_nothing_an_agent_or_person_sees_names_the_request() -> None:
    read = 0
    for folder in OFFERS:
        for path in (ROOT / folder).rglob("*"):
            if path.is_file() and path.suffix in {".py", ".ts", ".md", ".json"}:
                read += 1
                assert HANDOFF_SPEC.name not in path.read_text(encoding="utf-8"), path
    assert read > len(OFFERS)


def test_the_declared_refusals_are_the_ones_the_daemon_gives() -> None:
    assert set(HANDOFF_REFUSALS) == {
        handoff.NOT_CURRENT_HOP,
        handoff.NO_NEXT_MEMBER,
        handoff.CELL_NOT_READY,
        handoff.CELL_RETIRED_REASON,
        handoff.ALREADY_HANDED_OFF,
        handoff.NEXT_MEMBER_UNAVAILABLE,
        handoff.WORKFLOW_WORK,
        handoff.INVALID_REQUEST,
        handoff.SOURCE_NOT_SETTLED,
    }
