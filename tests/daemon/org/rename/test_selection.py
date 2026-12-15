"""Explicit org selectors resolve stable IDs before current state changes."""

from __future__ import annotations

import pytest

from mobe.core.domain.cells.kinds.org.membership.context.resolver import OrgContext
from mobe.core.domain.cells.kinds.org.membership.context.settings import (
    read_current,
    write_current,
)
from mobe.kernel import DaemonRequestError

FIRST_ID = "12345678-1234-4234-8234-123456789abc"
SECOND_ID = "22345678-1234-4234-8234-123456789abc"
FIRST_ORG = f"group-{FIRST_ID}"
SECOND_ORG = f"group-{SECOND_ID}"


def _context(tmp_path, *, duplicate_names: bool = False) -> OrgContext:
    second_name = "Shared name" if duplicate_names else "Other name"
    return OrgContext(
        tmp_path,
        {
            "orgs": [
                {
                    "org": FIRST_ORG,
                    "name": "Shared name",
                    "spaceId": FIRST_ID,
                    "role": "owner",
                    "state": "active",
                    "devices": 1,
                    "authorityDevice": True,
                },
                {
                    "org": SECOND_ORG,
                    "name": second_name,
                    "spaceId": SECOND_ID,
                    "role": "owner",
                    "state": "active",
                    "devices": 1,
                    "authorityDevice": True,
                },
            ],
            "leftOrgs": [],
        },
        lambda *args, **kwargs: None,
    )


@pytest.mark.parametrize(
    ("selector", "expected"),
    [
        (FIRST_ID, FIRST_ORG),
        (FIRST_ORG, FIRST_ORG),
        ("id:12345678", FIRST_ORG),
        ("Shared name", FIRST_ORG),
        ("name:Shared name", FIRST_ORG),
    ],
)
def test_use_accepts_unambiguous_id_and_name_selectors(
    tmp_path, selector: str, expected: str
) -> None:
    result = _context(tmp_path).use(org=selector)
    assert result["current"] == expected


def test_resolve_uses_the_same_selector_and_checks_explicit_space_id(tmp_path) -> None:
    context = _context(tmp_path)
    assert context.resolve(org="Shared name") == {
        "ok": True,
        "org": FIRST_ORG,
        "spaceId": FIRST_ID,
        "notices": [],
    }
    assert (
        context.resolve(org=f"id:{SECOND_ID[:12]}", space_id=SECOND_ID)["org"]
        == SECOND_ORG
    )
    with pytest.raises(DaemonRequestError) as caught:
        context.resolve(org="Shared name", space_id=SECOND_ID)
    assert caught.value.code == "INVALID_ARGUMENT"
    assert caught.value.data["candidates"] == [FIRST_ORG, SECOND_ORG]


def test_ambiguous_name_returns_stable_candidates_without_changing_current(
    tmp_path,
) -> None:
    write_current(tmp_path, FIRST_ORG)
    context = _context(tmp_path, duplicate_names=True)
    with pytest.raises(DaemonRequestError) as caught:
        context.use(org="Shared name")
    assert caught.value.code == "INVALID_ARGUMENT"
    assert caught.value.data["candidates"] == [FIRST_ORG, SECOND_ORG]
    assert context.current == FIRST_ORG
    assert read_current(tmp_path) == FIRST_ORG


def test_name_prefix_can_force_text_that_looks_like_an_id(tmp_path) -> None:
    context = _context(tmp_path)
    context.rows[0]["name"] = FIRST_ID
    context.active[FIRST_ORG]["name"] = FIRST_ID
    assert context.resolve(org=f"name:{FIRST_ID}")["org"] == FIRST_ORG
    with pytest.raises(DaemonRequestError):
        context.use(org="id:1234")
