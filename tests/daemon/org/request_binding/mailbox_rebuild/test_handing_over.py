"""A mailbox another device replaced is served until nothing needs it, and released only then."""

import json
from pathlib import Path
import time
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network.authorities import install_policy, update_policy
from mobe.core.domain.cells.kinds.org.network.request.address import OrgAddressV2, encode_address_v2
from mobe.core.domain.cells.kinds.org.network.request.invitations import upkeep
from mobe.core.domain.cells.kinds.org.network.request.scheduling.targets import scheduled_mailboxes
from mobe.core.domain.cells.kinds.user.interface import MailboxUnavailable
from mobe.identity import ORG_META_DOC, OrgRegistryUnavailable
from tests.daemon.org.request_binding.test_worker_same_account import MAILBOX_ID
from tests.support.tailnet_membership import key

from .support import Home, PowerLoss, Registry

OTHER = "mbx-other-device"


def _address(home: Home, mailbox_id: str) -> str:
    return encode_address_v2(OrgAddressV2(home.space, home.app.user_issuer, mailbox_id, key("server-any")))


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """One of two authorities; the other one published its mailbox and registered it."""

    fixture = Home(tmp_path, monkeypatch)
    try:
        acl = fixture.state["root_acl"]
        install_policy(fixture.fs, acl, "default", fixture.app.node_id)
        update_policy(fixture.fs, acl, add="node-other")
        fixture.registry = Registry(fixture.app.user_id, {fixture.space: _address(fixture, OTHER)})
        fixture.publish_from_another_device(OTHER)
        yield fixture
    finally:
        fixture.close()


def _assert_released(home: Home) -> None:
    assert MAILBOX_ID not in home.issuer.open
    assert not home.issuer.credential(MAILBOX_ID).exists()
    assert not upkeep.releasing(home.path, MAILBOX_ID)
    assert home.published() == OTHER
    assert home.issuer.created == []


def _assert_kept(home: Home) -> None:
    assert MAILBOX_ID in home.issuer.open
    assert home.issuer.credential(MAILBOX_ID).exists()
    assert not upkeep.releasing(home.path, MAILBOX_ID)


@pytest.mark.parametrize("restart", ["none", "before-the-answer", "after-the-answer"])
def test_a_request_in_the_replaced_mailbox_is_answered_before_it_is_released(home: Home, restart: str) -> None:
    request = home.ask(MAILBOX_ID)
    if restart == "before-the-answer":
        home.restart()

    home.poll()

    answer = home.answer(request)
    assert answer is not None and answer["decision"] == "approve"
    _assert_kept(home)
    assert home.registry.reads == 0
    if restart == "after-the-answer":
        home.restart()

    home.drive()

    _assert_released(home)
    assert home.answer(request) == answer
    assert home.registry.reads == 2


def test_a_replaced_mailbox_that_is_still_registered_keeps_answering(home: Home) -> None:
    home.registry.names[home.space] = _address(home, MAILBOX_ID)
    first = home.ask(MAILBOX_ID)

    home.drive()

    assert home.answer(first) is not None
    _assert_kept(home)
    assert home.registry.reads == 1
    second = home.ask(MAILBOX_ID)
    home.poll()
    assert home.answer(second) is not None

    home.registry.names[home.space] = _address(home, OTHER)
    home.restart()
    home.drive()

    _assert_released(home)


@pytest.mark.parametrize("failure", ["reply", "listing"])
def test_a_replaced_mailbox_with_unfinished_work_is_not_released(
    home: Home, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    request = home.ask(MAILBOX_ID)

    def lost(*_args: Any, **_fields: Any) -> Any:
        raise OSError("reply lost")

    with monkeypatch.context() as patched:
        if failure == "reply":
            patched.setattr(home.issuer, "reply_request", lost)
        else:
            patched.setattr(home.issuer, "fault", MailboxUnavailable("timeout"))
        home.drive()
        assert home.answer(request) is None
        _assert_kept(home)
        assert home.registry.reads == 0

    home.drive()

    assert home.answer(request) is not None
    _assert_released(home)


def test_a_mailbox_published_again_before_the_release_stays(home: Home) -> None:
    home.registry.after_read = lambda: home.publish_from_another_device(MAILBOX_ID)

    home.drive()

    assert home.registry.reads == 1
    _assert_kept(home)
    home.assert_receives()


@pytest.mark.parametrize("unreadable", ["registry", "directory"])
def test_nothing_is_released_while_the_registry_or_the_directory_cannot_be_read(
    home: Home, monkeypatch: pytest.MonkeyPatch, unreadable: str,
) -> None:
    read, dark = home.fs.read_text, [False]

    def read_text(space: str, node: Any) -> Any:
        if dark[0] and node == ORG_META_DOC:
            raise OSError("temporarily unreadable")
        return read(space, node)

    with monkeypatch.context() as patched:
        patched.setattr(home.fs, "read_text", read_text)
        if unreadable == "registry":
            home.registry.fault = OrgRegistryUnavailable("server-error")
        else:
            home.registry.after_read = lambda: dark.__setitem__(0, True)
        home.drive()
    assert home.registry.reads == 1
    _assert_kept(home)

    home.registry.fault, home.registry.after_read = None, lambda: None
    home.restart()
    home.drive()

    _assert_released(home)


def test_a_device_that_is_no_longer_an_authority_leaves_its_mailbox_alone(home: Home) -> None:
    request = home.ask(MAILBOX_ID)
    table = home.app._forwarding_supervisor.tailnets[home.state["root"]]
    table["authority"]["deviceId"] = "node-other"

    home.drive()

    assert home.answer(request) is None
    _assert_kept(home)


def test_a_replaced_mailbox_the_issuer_closed_is_settled(home: Home) -> None:
    home.issuer.open.discard(MAILBOX_ID)

    home.drive()

    _assert_released(home)


def test_an_unreadable_credential_of_a_replaced_mailbox_does_not_stop_the_pass(
    home: Home, monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = home.ask(MAILBOX_ID)

    def unreadable(_mailbox_id: str) -> bool:
        raise OSError("temporarily unreadable")

    with monkeypatch.context() as patched:
        patched.setattr(home.issuer, "holds_mailbox", unreadable)
        home.poll()
    assert home.answer(request) is None
    _assert_kept(home)

    home.drive()

    assert home.answer(request) is not None
    _assert_released(home)


def test_a_mailbox_published_but_never_recorded_is_answered_before_it_is_released(home: Home) -> None:
    """Our first mailbox closed, the next was published, and the power failed before its record was saved."""

    home.publish_from_another_device(MAILBOX_ID)
    home.registry.names[home.space] = _address(home, MAILBOX_ID)
    home.issuer.open.discard(MAILBOX_ID)
    home.power.armed = ("directory", "after")
    with pytest.raises(PowerLoss):
        home.drive()
    (unrecorded,) = home.issuer.created
    assert (home.published(), home.recorded()) == (unrecorded, MAILBOX_ID)
    request = home.ask(unrecorded)
    home.publish_from_another_device(OTHER)
    home.registry.names[home.space] = _address(home, OTHER)
    home.restart()

    scheduled = scheduled_mailboxes(home.app, home.space, int(time.time() * 1000), 0.0)
    assert {work.key.mailbox_id for work in scheduled} == {MAILBOX_ID, unrecorded}
    home.poll()

    answer = home.answer(request)
    assert answer is not None and answer["decision"] == "approve"
    assert unrecorded in home.issuer.open
    assert not upkeep.releasing(home.path, unrecorded)
    home.restart()
    home.drive()

    assert home.issuer.open == set()
    assert home.issuer.local_mailboxes() == ()
    assert home.answer(request) == answer
    assert home.published() == OTHER
    assert home.issuer.created == [unrecorded]


def _mark_for_release(home: Home) -> None:
    home.poll()
    assert upkeep.releasing(home.path, MAILBOX_ID)


@pytest.mark.parametrize("named_by", ["registry", "directory"])
def test_a_mailbox_named_again_before_it_closes_is_served_again(home: Home, named_by: str) -> None:
    """For the registry: our address was on its way there while the other device published again."""

    _mark_for_release(home)
    if named_by == "registry":
        home.registry.names[home.space] = _address(home, MAILBOX_ID)
    else:
        home.publish_from_another_device(MAILBOX_ID)

    home._upkeep()

    _assert_kept(home)
    request = home.ask(MAILBOX_ID)
    home.poll()
    assert home.answer(request) is not None
    home.drive()
    _assert_kept(home)

    home.publish_from_another_device(OTHER)
    home.registry.names[home.space] = _address(home, OTHER)
    home.restart()
    home.drive()
    _assert_released(home)


@pytest.mark.parametrize("unreadable", ["registry", "directory", "malformed"])
def test_a_mailbox_is_served_again_when_the_last_check_cannot_be_made(
    home: Home, monkeypatch: pytest.MonkeyPatch, unreadable: str,
) -> None:
    """A request that arrives meanwhile is answered before the mailbox closes."""

    _mark_for_release(home)
    read, refused = home.fs.read_text, []

    def read_text(space: str, node: Any) -> Any:
        if node == ORG_META_DOC:
            refused.append(node)
            raise OSError("temporarily unreadable")
        return read(space, node)

    with monkeypatch.context() as patched:
        if unreadable == "registry":
            home.registry.fault = OrgRegistryUnavailable("server-error")
        elif unreadable == "directory":
            patched.setattr(home.fs, "read_text", read_text)
        else:
            home.publish_from_another_device("")
        home._upkeep()
    _assert_kept(home)
    assert refused if unreadable == "directory" else home.registry.reads == 2
    request = home.ask(MAILBOX_ID)

    home.registry.fault = None
    home.publish_from_another_device(OTHER)
    home._upkeep()
    home.poll()

    assert home.answer(request) is not None
    _assert_kept(home)
    home.restart()
    home.drive()
    _assert_released(home)


@pytest.mark.parametrize("answer", ["named", "unreadable"])
def test_making_room_does_not_close_a_mailbox_that_may_be_named(home: Home, answer: str) -> None:
    _mark_for_release(home)
    if answer == "named":
        home.registry.names[home.space] = _address(home, MAILBOX_ID)
    else:
        home.registry.fault = OrgRegistryUnavailable("server-error")

    freed = upkeep.reclaim_one(home.path, home.app._request_mailbox_ports, home.app._log, int(time.time() * 1000))

    assert freed is False
    assert home.registry.reads == 2
    _assert_kept(home)


@pytest.mark.parametrize("step", ["scan", "publication"])
def test_another_open_mailbox_of_ours_is_answered_before_it_is_released(home: Home, step: str) -> None:
    second = "mbx-second"
    home.publish_from_another_device(MAILBOX_ID)
    home.registry.names[home.space] = _address(home, MAILBOX_ID)
    home.issuer.adopt(second, home.space)
    request = home.ask(second)

    if step == "scan":
        home.scan()
    else:
        assert home.open_mailbox() is not None
    home._upkeep()
    home._upkeep()

    assert (home.published(), home.recorded()) == (MAILBOX_ID, MAILBOX_ID)
    assert second in home.issuer.open
    home.poll()
    assert home.answer(request) is not None
    home.drive()
    assert second not in home.issuer.open
    home.assert_receives()


def test_the_mailbox_of_a_deleted_organization_closes_without_the_check(home: Home) -> None:
    home.registry.names[home.space] = _address(home, MAILBOX_ID)
    home.fs.write_text(home.space, ORG_META_DOC, json.dumps({**home.meta(), "state": "deleted"}))
    upkeep.mark_deleted_org(home.path, home.space)

    home._upkeep()

    assert MAILBOX_ID not in home.issuer.open
    assert not upkeep.releasing(home.path, MAILBOX_ID)
    assert home.registry.reads == 0


def test_our_own_replaced_mailbox_is_released_once_the_new_address_is_registered(home: Home) -> None:
    home.publish_from_another_device(MAILBOX_ID)
    home.registry.names[home.space] = _address(home, MAILBOX_ID)
    home.issuer.open.discard(MAILBOX_ID)

    home.drive()

    (current,) = home.issuer.created
    assert home.published() == current
    assert home.issuer.credential(MAILBOX_ID).exists()

    home.registry.names[home.space] = _address(home, current)
    home.restart()
    home.drive()

    assert not home.issuer.credential(MAILBOX_ID).exists()
    home.assert_receives()


def test_an_organization_deleted_during_the_last_check_still_closes_its_mailbox(home: Home) -> None:
    _mark_for_release(home)
    home.registry.names[home.space] = _address(home, MAILBOX_ID)

    deletions = []

    def deleted() -> None:
        deletions.append(home.space)
        home.fs.write_text(home.space, ORG_META_DOC, json.dumps({**home.meta(), "state": "deleted"}))
        upkeep.mark_deleted_org(home.path, home.space)

    home.registry.after_read = deleted

    home._upkeep()

    assert deletions == [home.space]
    assert MAILBOX_ID not in home.issuer.open
    assert not upkeep.releasing(home.path, MAILBOX_ID)
