"""A public mailbox receives again after the power fails at any step of its replacement."""

from pathlib import Path
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network.request import policy
from mobe.core.domain.cells.kinds.org.network.request.invitations import upkeep
from mobe.core.domain.cells.kinds.user.interface import (
    MailboxNotLoggedIn, MailboxUnauthorized, MailboxUnavailable,
)
from mobe.identity import ORG_META_DOC
from tests.daemon.org.request_binding.test_worker_same_account import MAILBOX_ID

from .support import Home, PowerLoss

LAST_STEP = 12


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    fixture = Home(tmp_path, monkeypatch)
    try:
        yield fixture
    finally:
        fixture.close()


def _damage(home: Home, damage: str) -> frozenset[str]:
    """Make the published mailbox unusable; return the mailboxes this home can no longer close."""

    if damage == "closed":
        home.issuer.open.discard(MAILBOX_ID)
        return frozenset()
    credential = home.issuer.credential(MAILBOX_ID)
    if damage == "lost":
        credential.unlink()
    elif damage == "refused":
        home.issuer.damage_credential(MAILBOX_ID)
    else:
        credential.write_text("{broken", encoding="utf-8")
    return frozenset({MAILBOX_ID})


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("step", range(1, LAST_STEP + 1))
@pytest.mark.parametrize("damage", ["closed", "lost", "refused"])
def test_power_loss_at_any_step_heals_while_the_account_has_room(
    home: Home, damage: str, step: int, when: str,
) -> None:
    """Between create and saving its credential, the new mailbox is lost and stays open at the issuer.

    This device cannot find or close it, so recovery needs room for another one.
    """

    unreachable = _damage(home, damage)
    home.power.armed = (step, when)
    try:
        home.drive()
    except PowerLoss:
        pass
    lost = home.issuer.orphans() - unreachable
    assert len(lost) == int((home.power.steps[-1], when) in {("create", "after"), ("credential", "before")})
    home.restart()

    home.drive()

    home.assert_receives(unreachable=unreachable | lost)


@pytest.mark.parametrize("damage", ["closed", "lost", "corrupt", "refused"])
def test_an_undisturbed_replacement_publishes_before_it_gives_up_the_old_credential(home: Home, damage: str) -> None:
    unreachable = _damage(home, damage)

    home.drive()

    steps = list(home.power.steps)
    assert 0 < len(steps) < LAST_STEP
    assert "forget" not in steps[:steps.index("directory")]
    assert home.issuer.created == [home.published()]
    home.assert_receives(unreachable=unreachable)


def test_an_unreadable_directory_during_a_replacement_heals_once_it_is_readable(
    home: Home, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _damage(home, "closed")
    dark = [False]
    read, checked = home.fs.read_text, policy._require_live_mailbox_authority

    def read_text(space: str, node: Any) -> Any:
        if dark[0] and node == ORG_META_DOC:
            raise OSError("temporarily unreadable")
        return read(space, node)

    def checked_then_dark(*args: Any) -> Any:
        dark[0] = True
        return checked(*args)

    with monkeypatch.context() as patched:
        patched.setattr(home.fs, "read_text", read_text)
        patched.setattr(policy, "_require_live_mailbox_authority", checked_then_dark)
        home.drive()
        assert dark == [True]
    home.restart()
    assert home.published() == MAILBOX_ID

    home.drive()

    home.assert_receives()


def test_a_missing_private_record_is_repaired_without_another_mailbox(home: Home) -> None:
    for record in (home.path / "state/org/request-mailbox/mailboxes").glob("*.json"):
        record.unlink()

    home.drive()

    assert home.issuer.created == []
    assert home.published() == MAILBOX_ID
    home.assert_receives()


def test_an_unreadable_credential_is_not_treated_as_a_missing_one(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    from mobe.core.domain.cells.kinds.user.onboarding.credentials.mailbox import capability

    def unreadable(*_args: Any, **_kwargs: Any) -> Any:
        raise PermissionError("temporarily unreadable")

    with monkeypatch.context() as patched:
        patched.setattr(capability, "read_private_file", unreadable)
        assert home.candidates() == []
        home.drive()
        assert home.issuer.created == []
        assert home.published() == MAILBOX_ID

    home.drive()
    assert home.issuer.created == []
    home.assert_receives()


@pytest.mark.parametrize("fault", [
    MailboxUnauthorized("authority-unauthenticated"),
    MailboxUnauthorized("authority-unauthenticated", remote_error="invalid_token"),
    MailboxUnauthorized("authority-forbidden", remote_error="invalid_capability"),
    MailboxNotLoggedIn("relogin-required"),
    MailboxUnavailable("timeout"),
    TimeoutError(),
], ids=["401-without-reason", "401-other-reason", "403", "sign-in", "unavailable", "timeout"])
def test_only_a_definitely_refused_credential_causes_a_rebuild(home: Home, fault: Exception) -> None:
    home.issuer.fault = fault

    home.drive()

    assert home.issuer.created == []
    assert home.published() == MAILBOX_ID
    home.issuer.fault = None
    home.assert_receives()


def test_a_leftover_with_a_refused_credential_is_dropped_and_not_reported_closed(home: Home) -> None:
    _damage(home, "refused")

    home.drive()

    assert not home.issuer.credential(MAILBOX_ID).exists()
    assert not upkeep.releasing(home.path, MAILBOX_ID)
    events = [event for _, event, _ in home.app.events]
    assert events.count("org.org.mailbox.credential_dropped") == 1
    assert "org.org.mailbox.released" not in events
    assert "org.org.mailbox.release_failed" not in events


def test_an_invitation_mailbox_with_a_refused_credential_is_left_as_it_was(home: Home) -> None:
    box, local_id = "mbx-invitations", upkeep.INVITE_PREFIX + home.space
    home.issuer.adopt(box, local_id)
    home.issuer.damage_credential(box)
    service = home.app.org_request_admission.authority_service()
    with pytest.raises(MailboxUnauthorized):
        policy.obtain_mailbox(service, home.app._request_mailbox_ports, local_id, home.app.user_issuer)

    upkeep._mark(home.path, home.space, box)
    home.drive()

    assert home.issuer.credential(box).exists()
    assert upkeep.releasing(home.path, box)
