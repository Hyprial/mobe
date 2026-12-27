"""A mailbox that another device published is not overwritten, and is rebuilt only by a sole authority."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.daemon_wiring.onboarding.org_registry import OrgRegistryLifecycle
from mobe.core.domain.cells.kinds.org.network.authorities import PATH, install_policy, update_policy
from mobe.core.domain.cells.kinds.org.network.request import read_accept_requests
from mobe.core.domain.cells.kinds.org.network.request.address import decode_address_v2
from mobe.core.domain.cells.kinds.org.network.request.operations import ipc_org_request_policy_set
from mobe.identity import ORG_META_DOC, OrgRegistryRecord
from tests.daemon.org.request_binding.test_worker_same_account import MAILBOX_ID

from .support import Home

OTHER = "mbx-other-device"


@pytest.fixture
def home(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    fixture = Home(tmp_path, monkeypatch, scope=getattr(request, "param", "root"))
    try:
        yield fixture
    finally:
        fixture.close()


def test_opening_a_mailbox_gives_way_to_one_published_in_the_meantime(home: Home) -> None:
    home.issuer.open.discard(MAILBOX_ID)
    home.issuer.after_create = home.publish_from_another_device

    assert home.open_mailbox() is None

    assert home.published() == OTHER
    assert home.recorded() == MAILBOX_ID


def test_turning_requests_on_keeps_a_mailbox_published_in_the_meantime(home: Home) -> None:
    home.fs.write_text(home.space, ORG_META_DOC, json.dumps({**home.meta(), "acceptRequests": False}))
    home.issuer.open.discard(MAILBOX_ID)
    home.issuer.after_create = home.publish_from_another_device

    result = ipc_org_request_policy_set(home.app, {"org": home.org, "accept": True})

    assert result == {"org": home.org, "accept": True}
    assert read_accept_requests(home.fs, home.space) is True
    assert home.published() == OTHER


@pytest.mark.parametrize("before", ["another-mailbox", "none"])
def test_a_scan_does_not_replace_a_mailbox_published_after_it(
    home: Home, monkeypatch: pytest.MonkeyPatch, before: str,
) -> None:
    if before == "none":
        meta = home.meta()
        del meta["requestMailbox"]
        home.fs.write_text(home.space, ORG_META_DOC, json.dumps(meta))
    else:
        home.issuer.credential(MAILBOX_ID).unlink()
    admission = home.app.org_request_admission
    open_mailbox, answers = admission.open_mailbox, []

    def published_after_the_scan(org: str, **options: Any) -> Any:
        home.publish_from_another_device()
        answers.append(open_mailbox(org, **options))
        return answers[-1]

    monkeypatch.setattr(admission, "open_mailbox", published_after_the_scan)
    steps = len(home.power.steps)

    home.scan()

    assert answers == [None]
    assert home.published() == OTHER
    assert home.power.steps[steps:] == []


def test_a_caller_without_a_scan_still_replaces_the_published_mailbox(home: Home) -> None:
    home.publish_from_another_device()

    assert home.open_mailbox() is not None

    home.assert_receives()


@pytest.mark.parametrize("home", ["root", "child"], indirect=True)
def test_a_mailbox_of_another_authority_is_left_alone(home: Home) -> None:
    """With a child, the root organization has no mailbox yet, so backfill may open that one only."""

    acl = home.state["root_acl"]
    install_policy(home.fs, acl, "default", home.app.node_id)
    update_policy(home.fs, acl, add="node-other")
    home.publish_from_another_device()

    home.drive()

    assert home.published() == OTHER
    assert set(home.issuer.created_for) <= {home.state["root"]} - {home.space}


@pytest.mark.parametrize("listed", [True, False], ids=["listed", "no-document"])
def test_the_only_authority_rebuilds_a_mailbox_it_cannot_use(home: Home, listed: bool) -> None:
    if listed:
        install_policy(home.fs, home.state["root_acl"], "default", home.app.node_id)
    home.publish_from_another_device()

    home.drive()

    assert home.published() != OTHER
    home.assert_receives()


def test_an_unreadable_authority_document_does_not_cause_a_rebuild(home: Home) -> None:
    acl = home.state["root_acl"]
    install_policy(home.fs, acl, "default", home.app.node_id)
    home.fs.write_text(acl, PATH, "{broken")
    home.publish_from_another_device()

    home.drive()

    assert home.published() == OTHER
    assert home.issuer.created == []


def test_a_mailbox_this_device_does_not_receive_is_not_registered(home: Home) -> None:
    registered, reads = {home.space: "registered-by-the-other-device"}, []

    def get_org(org_id: str) -> OrgRegistryRecord:
        reads.append(org_id)
        return OrgRegistryRecord(org_id, "group", home.app.user_id, 100, registered[org_id])

    registry = SimpleNamespace(
        get_org=get_org, set_join_address=lambda org_id, locator: registered.update({org_id: locator}),
    )
    admission = home.app.org_request_admission
    admission.org_registry_claim = lambda: registry
    admission.registry_lifecycle = OrgRegistryLifecycle(admission)

    home.publish_from_another_device()
    admission.publish_address(home.org)

    assert reads == [home.space]
    assert registered == {home.space: "registered-by-the-other-device"}

    home.publish_from_another_device(MAILBOX_ID)
    admission.publish_address(home.org)

    assert reads == [home.space] * 2
    assert decode_address_v2(registered[home.space]).mailbox_id == MAILBOX_ID
