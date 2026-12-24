"""A mailbox another device replaced is served until nothing needs it, and released only then."""

import json
from pathlib import Path
import time
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network.authorities import install_policy, update_policy
from mobe.core.domain.cells.kinds.org.network.request import read_private_mailbox
from mobe.core.domain.cells.kinds.org.network.request.address import OrgAddressV2, encode_address_v2
from mobe.core.domain.cells.kinds.org.network.request.invitations import upkeep
from mobe.core.domain.cells.kinds.org.network.request.scheduling.targets import scheduled_mailboxes
from mobe.core.domain.cells.kinds.org.network.request.store import MailboxStoreError
from mobe.core.domain.cells.kinds.user.interface import MailboxUnavailable
from mobe.identity import ORG_META_DOC, MailboxNotFound, OrgRegistryUnavailable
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
    home.issuer.damage_credential(MAILBOX_ID)

    home.drive()

    (current,) = home.issuer.created
    assert home.published() == current
    assert home.issuer.credential(MAILBOX_ID).exists()

    home.registry.names[home.space] = _address(home, current)
    home.restart()
    home.drive()

    assert not home.issuer.credential(MAILBOX_ID).exists()
    home.assert_receives(unreachable=frozenset({MAILBOX_ID}))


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


def _answered_then_released(home: Home, request: str) -> None:
    home._upkeep()
    _assert_kept(home)
    home.poll()
    assert home.answer(request) is not None
    home.restart()
    home.drive()
    _assert_released(home)


def _close_fails(home: Home, patched: pytest.MonkeyPatch, *, closed: bool = False) -> list[str]:
    """Let every close time out, after the issuer did close the mailbox with ``closed``; return the attempts."""

    asked = []

    def close_mailbox(mailbox_id: str, **_: Any) -> None:
        asked.append(mailbox_id)
        if closed:
            home.issuer.open.discard(mailbox_id)
        raise MailboxUnavailable("timeout")

    patched.setattr(home.issuer, "close_mailbox", close_mailbox)
    return asked


@pytest.mark.parametrize("closing", ["background", "making-room"])
def test_a_mailbox_whose_close_failed_is_served_again(
    home: Home, monkeypatch: pytest.MonkeyPatch, closing: str,
) -> None:
    _mark_for_release(home)
    with monkeypatch.context() as patched:
        asked = _close_fails(home, patched)
        if closing == "background":
            home._upkeep()
        else:
            ports = home.app._request_mailbox_ports
            assert upkeep.reclaim_one(home.path, ports, home.app._log, int(time.time() * 1000)) is False
    assert asked == [MAILBOX_ID]
    assert [event for _, event, _ in home.app.events].count("org.org.mailbox.release_failed") == 1
    _assert_kept(home)

    _answered_then_released(home, home.ask(MAILBOX_ID))


@pytest.mark.parametrize("registry", ["names-another", "names-it", "unreadable"])
@pytest.mark.parametrize("answer", [410, 404])
def test_a_close_that_timed_out_after_it_worked_settles_with_the_next_poll(
    home: Home, monkeypatch: pytest.MonkeyPatch, answer: int, registry: str,
) -> None:
    _mark_for_release(home)
    with monkeypatch.context() as patched:
        asked = _close_fails(home, patched, closed=True)
        home._upkeep()
    assert asked == [MAILBOX_ID]
    assert not upkeep.releasing(home.path, MAILBOX_ID)
    if registry == "names-it":
        home.registry.names[home.space] = _address(home, MAILBOX_ID)
    elif registry == "unreadable":
        home.registry.fault = OrgRegistryUnavailable("server-error")
    calls, listing, close = [], home.issuer.list_requests, home.issuer.close_mailbox

    def list_requests(mailbox_id: str, **options: Any) -> Any:
        calls.append(("list", mailbox_id))
        if answer == 404 and mailbox_id not in home.issuer.open:
            raise MailboxNotFound("mailbox-not-found", remote_error="mailbox_not_found")
        return listing(mailbox_id, **options)

    def close_mailbox(mailbox_id: str, **options: Any) -> None:
        calls.append(("close", mailbox_id))
        close(mailbox_id, **options)

    monkeypatch.setattr(home.issuer, "list_requests", list_requests)
    monkeypatch.setattr(home.issuer, "close_mailbox", close_mailbox)

    home.poll()

    assert calls == [("list", MAILBOX_ID)]
    _assert_released(home)
    record = read_private_mailbox(home.path, home.space)
    assert record is not None and record["state"] == "closed"
    home.drive()
    home.restart()
    home.drive()
    assert calls == [("list", MAILBOX_ID)]
    _assert_released(home)


@pytest.mark.parametrize("left", ["by-an-earlier-run", "long-ago", "in-the-future", "without-a-time"])
def test_a_marker_left_from_before_does_not_close_the_mailbox(home: Home, left: str) -> None:
    _mark_for_release(home)
    request = home.ask(MAILBOX_ID)
    if left == "by-an-earlier-run":
        home.restart()
    else:
        path = upkeep._marker_path(home.path, MAILBOX_ID)
        row = json.loads(path.read_text(encoding="utf-8"))
        row.pop("emptiedAtMs", None)
        if left != "without-a-time":
            hours = -1 if left == "long-ago" else 1
            row["emptiedAtMs"] = int(time.time() * 1000) + hours * 3_600_000
        path.write_text(json.dumps(row), encoding="utf-8")

    _answered_then_released(home, request)


@pytest.mark.parametrize("kind", ["deleted-organization", "invitations"])
def test_other_markers_outlive_a_failed_close_and_a_restart(
    home: Home, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    if kind == "invitations":
        box = "mbx-invitations"
        home.issuer.adopt(box, upkeep.INVITE_PREFIX + home.space)
        upkeep._mark(home.path, home.space, box)
    else:
        box = MAILBOX_ID
        home.fs.write_text(home.space, ORG_META_DOC, json.dumps({**home.meta(), "state": "deleted"}))
        upkeep.mark_deleted_org(home.path, home.space)
    with monkeypatch.context() as patched:
        asked = _close_fails(home, patched)
        home._upkeep()
    assert asked == [box]
    assert upkeep.releasing(home.path, box)

    home.restart()
    home._upkeep()

    assert box not in home.issuer.open
    assert not upkeep.releasing(home.path, box)


def test_a_mailbox_of_an_organization_that_is_not_listed_is_served_again(
    home: Home, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The list also leaves out organizations that are damaged or still being joined."""

    _mark_for_release(home)
    request = home.ask(MAILBOX_ID)
    with monkeypatch.context() as patched:
        patched.setattr(home.fs, "spaces", lambda: ())
        home._upkeep()

    _answered_then_released(home, request)


def test_a_deletion_marker_of_an_earlier_version_still_closes_the_mailbox(
    home: Home, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It has no flag, and by now the organization is no longer listed."""

    marker = {"version": 1, "spaceId": home.space, "mailboxId": MAILBOX_ID}
    upkeep._write_json(upkeep._marker_path(home.path, MAILBOX_ID), marker)
    monkeypatch.setattr(home.fs, "spaces", lambda: ())

    home._upkeep()

    assert MAILBOX_ID not in home.issuer.open
    assert not upkeep.releasing(home.path, MAILBOX_ID)


def test_making_room_does_not_mark_a_mailbox_that_was_just_taken_back(
    home: Home, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The background took the marker back after the reclaim had listed the marked mailboxes."""

    _mark_for_release(home)
    request = home.ask(MAILBOX_ID)
    listed, taken = home.issuer.local_mailboxes, []

    def local_mailboxes() -> Any:
        if not taken:
            taken.append(MAILBOX_ID)
            upkeep._marker_path(home.path, MAILBOX_ID).unlink()
        return listed()

    with monkeypatch.context() as patched:
        patched.setattr(home.issuer, "local_mailboxes", local_mailboxes)
        ports = home.app._request_mailbox_ports
        in_two_hours = int(time.time() * 1000) + 7_200_000
        assert upkeep.reclaim_one(home.path, ports, home.app._log, in_two_hours) is False
    assert taken == [MAILBOX_ID]

    _answered_then_released(home, request)


def test_a_mailbox_marked_long_after_it_was_found_empty_is_served_again(
    home: Home, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The computer slept between the empty listing and the marker."""

    awake, asleep = time.time, []

    def sleep() -> None:
        if not asleep:
            asleep.append(3 * 3_600)
            patched.setattr(time, "time", lambda: awake() + asleep[0])

    with monkeypatch.context() as patched:
        home.registry.after_read = sleep
        home.poll()
        assert asleep
        assert upkeep.releasing(home.path, MAILBOX_ID)
        home._upkeep()
    _assert_kept(home)

    _answered_then_released(home, home.ask(MAILBOX_ID))


def test_a_directory_that_names_no_mailbox_does_not_close_the_replaced_one(home: Home) -> None:
    _mark_for_release(home)
    request = home.ask(MAILBOX_ID)
    meta = {name: value for name, value in home.meta().items() if name != "requestMailbox"}
    home.fs.write_text(home.space, ORG_META_DOC, json.dumps(meta))

    home._upkeep()

    _assert_kept(home)
    home.publish_from_another_device(OTHER)
    _answered_then_released(home, request)


def test_a_deletion_marker_that_cannot_be_read_now_is_not_taken_back(
    home: Home, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mark_for_release(home)
    home.registry.names[home.space] = _address(home, MAILBOX_ID)
    read, refused = upkeep._read_json, []

    def unreadable(path: Path) -> Any:
        if path == upkeep._marker_path(home.path, MAILBOX_ID):
            refused.append(path)
            raise MailboxStoreError("temporarily unreadable")
        return read(path)

    def deleted() -> None:
        home.fs.write_text(home.space, ORG_META_DOC, json.dumps({**home.meta(), "state": "deleted"}))
        upkeep.mark_deleted_org(home.path, home.space)
        patched.setattr(upkeep, "_read_json", unreadable)

    with monkeypatch.context() as patched:
        home.registry.after_read = deleted
        home._upkeep()
    assert refused
    assert upkeep.releasing(home.path, MAILBOX_ID)

    home.restart()
    home._upkeep()

    assert MAILBOX_ID not in home.issuer.open
    assert not upkeep.releasing(home.path, MAILBOX_ID)


@pytest.mark.parametrize("failing", ["records", "credential"])
def test_the_cleanup_of_a_closed_replaced_mailbox_is_finished_by_a_later_poll(
    home: Home, monkeypatch: pytest.MonkeyPatch, failing: str,
) -> None:
    home.issuer.open.discard(MAILBOX_ID)
    failed = []

    def fails(*_args: Any, **_options: Any) -> Any:
        failed.append(failing)
        raise MailboxStoreError("temporarily unwritable")

    with monkeypatch.context() as patched:
        if failing == "records":
            patched.setattr(upkeep, "_settle", fails)
        else:
            patched.setattr(home.issuer, "forget_mailbox_capability", fails)
        home.poll()
    assert failed == [failing]

    home.poll()

    _assert_released(home)
    record = read_private_mailbox(home.path, home.space)
    assert record is not None and record["state"] == "closed"
