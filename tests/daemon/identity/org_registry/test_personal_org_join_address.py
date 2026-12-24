"""Tests for personal-org join-address lookup and ungated locator publishing."""

from __future__ import annotations

from threading import Lock
from types import SimpleNamespace

import pytest

from mobe.identity import (
    OrgRegistryNotLoggedIn,
    OrgRegistryPrincipalMismatch,
    OrgRegistryRecord,
    OrgRegistryUnauthorized,
    OrgRegistryUnavailable,
)
from mobe.kernel import DaemonRequestError, ipc_errors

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


ORG = "group-team"


def _unavailable(_org):
    raise DaemonRequestError("MEMBERSHIP_NOT_INITIALIZED", "no authority key")


def _created_default(lifecycle, registry, existing):
    outcome = SimpleNamespace(org_id=existing.org_id, created={"org": ORG, "spaceId": existing.org_id})
    lifecycle._created_default(lifecycle.admission.principal(), registry, outcome, existing, fresh=False)


def _switch_off_setup(monkeypatch, *, accept, locator=_unavailable):
    existing = record(default=True, address="existing-locator")
    lifecycle, registry, calls = harness(monkeypatch, rows=[existing])
    lifecycle.admission.accepts_requests = lambda _org: accept
    lifecycle.admission.locator = locator
    lifecycle.app._public_addresses = {ORG: (None, 0.0, True)}
    return lifecycle, registry, calls, existing


def test_discovery_with_the_switch_off_leaves_an_unreadable_address_for_later(monkeypatch):
    lifecycle, registry, calls, existing = _switch_off_setup(monkeypatch, accept=False)

    _created_default(lifecycle, registry, existing)

    assert calls == [("upsert", existing.org_id)]
    assert lifecycle.app._public_addresses == {}


def test_discovery_with_the_switch_off_leaves_a_refused_address_write_for_later(monkeypatch):
    lifecycle, registry, calls, existing = _switch_off_setup(
        monkeypatch, accept=False, locator=lambda _org: "new-locator",
    )

    def refuse(*_args):
        raise OrgRegistryUnavailable("server-error")

    registry.set_join_address = refuse

    _created_default(lifecycle, registry, existing)

    assert calls == [("upsert", existing.org_id)]
    assert lifecycle.app._public_addresses == {}


@pytest.mark.parametrize(
    "accept, code",
    [(True, "MEMBERSHIP_NOT_INITIALIZED"), (False, ipc_errors.IDENTITY_CONFLICT)],
    ids=["switch-on", "identity"],
)
def test_discovery_still_raises_an_address_failure(monkeypatch, accept, code):
    def locator(_org):
        raise DaemonRequestError(code, "refused")

    lifecycle, registry, _, existing = _switch_off_setup(monkeypatch, accept=accept, locator=locator)

    with pytest.raises(DaemonRequestError) as raised:
        _created_default(lifecycle, registry, existing)
    assert raised.value.code == code


def _real_admission(monkeypatch, lifecycle, existing):
    from mobe.core.app.daemon_wiring.onboarding import org_mailbox, org_registry
    from mobe.core.domain.cells.kinds.org.network.request import operations

    admission = lifecycle.admission
    admission.registry_lifecycle = lifecycle
    admission._registry_policy_lock = Lock()
    monkeypatch.setattr(org_mailbox, "ipc_org_request_policy_set", lambda _app, params: params)
    monkeypatch.setattr(operations, "registry_directory_id", lambda *_: existing.org_id)
    monkeypatch.setattr(org_registry, "registry_directory_id", lambda *_: existing.org_id)
    return org_mailbox.OrgRequestAdmission, admission


def test_turning_the_switch_off_succeeds_and_the_address_is_published_again(monkeypatch):
    lifecycle, _, calls, existing = _switch_off_setup(monkeypatch, accept=False)
    real, admission = _real_admission(monkeypatch, lifecycle, existing)

    assert real.set_policy(admission, ORG, False) == {"org": ORG, "accept": False}

    assert calls == []
    assert lifecycle.app._public_addresses == {}
    with pytest.raises(DaemonRequestError):
        real.publish_address(admission, ORG)


def test_turning_the_switch_on_still_raises_an_address_failure(monkeypatch):
    lifecycle, _, _, existing = _switch_off_setup(monkeypatch, accept=True)
    real, admission = _real_admission(monkeypatch, lifecycle, existing)

    with pytest.raises(DaemonRequestError):
        real.set_policy(admission, ORG, True)
