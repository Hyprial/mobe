"""Tests for personal-org join-address lookup and ungated locator publishing."""

from __future__ import annotations

import pytest

from mobe.identity import (
    OrgRegistryNotLoggedIn,
    OrgRegistryPrincipalMismatch,
    OrgRegistryRecord,
    OrgRegistryUnauthorized,
    OrgRegistryUnavailable,
)

from .test_org_registry_lifecycle import OTHER_ID, harness, record

PERSONAL_OTHER_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def test_discover_reads_join_address_for_member_personal_org(monkeypatch):
    default = record(default=True, address="default-locator")
    personal_member = OrgRegistryRecord(PERSONAL_OTHER_ID, "personal", None, 100, None)
    lifecycle, registry, calls = harness(monkeypatch, rows=[default, personal_member])
    registry.get_join_address = (
        lambda org_id: "personal-member-locator" if org_id == PERSONAL_OTHER_ID else None
    )
    lifecycle.admission.request = (
        lambda address, **_: calls.append(("request", address))
        or {"spaceId": PERSONAL_OTHER_ID if address == "personal-member-locator" else default.org_id}
    )

    lifecycle.discover()
    assert ("request", "personal-member-locator") in calls


@pytest.mark.parametrize(
    "outcome",
    [
        None,
        OrgRegistryUnauthorized("forbidden"),
        OrgRegistryUnavailable("server-error"),
    ],
)
def test_discover_skips_member_personal_org_quietly_on_old_service(monkeypatch, outcome):
    default = record(default=True, address="default-locator")
    personal_member = OrgRegistryRecord(PERSONAL_OTHER_ID, "personal", None, 100, None)
    other_group = record(org_id=OTHER_ID, default=False, address="group-locator", uid=None)
    lifecycle, registry, calls = harness(monkeypatch, rows=[default, personal_member, other_group])

    def get_join_address(org_id: str) -> str | None:
        if org_id == PERSONAL_OTHER_ID:
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return None

    registry.get_join_address = get_join_address
    lifecycle.admission.request = (
        lambda address, **_: calls.append(("request", address))
        or {"spaceId": OTHER_ID if address == "group-locator" else default.org_id}
    )

    lifecycle.discover()
    assert ("request", "group-locator") in calls
    assert not any(event == "org.request.failed" for _, _, event, _ in lifecycle.app.logs)


@pytest.mark.parametrize(
    "identity_error",
    [
        OrgRegistryPrincipalMismatch("identity-changed"),
        OrgRegistryNotLoggedIn("not-logged-in"),
    ],
)
def test_discover_raises_identity_error_from_personal_org_join_address(monkeypatch, identity_error):
    default = record(default=True, address="default-locator")
    personal_member = OrgRegistryRecord(PERSONAL_OTHER_ID, "personal", None, 100, None)
    lifecycle, registry, _ = harness(monkeypatch, rows=[default, personal_member])

    def get_join_address(_org_id: str) -> str | None:
        raise identity_error

    registry.get_join_address = get_join_address
    with pytest.raises(Exception) as err:
        lifecycle.discover()
    assert getattr(err.value, "code", None) == identity_error.code


def test_policy_committed_uses_ungated_locator_and_skips_when_none(monkeypatch):
    from mobe.core.app.daemon_wiring.onboarding import org_registry

    existing = record(address="existing-locator")
    lifecycle, _, calls = harness(monkeypatch, rows=[existing])
    monkeypatch.setattr(org_registry, "registry_directory_id", lambda *_: existing.org_id)
    lifecycle.admission.locator = lambda _org: None

    lifecycle.policy_committed("group-team", existing.org_id)
    assert not any(call[0] == "locator" for call in calls)

    lifecycle.admission.locator = lambda _org: "new-locator"
    lifecycle.policy_committed("group-team", existing.org_id)
    assert ("locator", existing.org_id, "new-locator") in calls
