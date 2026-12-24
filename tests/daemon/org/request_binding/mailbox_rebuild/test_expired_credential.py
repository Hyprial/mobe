"""An approval whose credential ran out is issued again instead of being sent."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
import time
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network.request import (
    deterministic_operation_id,
    existing_seat_issuances,
    process_org_mailbox_once,
    read_request_record,
)
from mobe.core.domain.cells.kinds.org.network.request import worker
from mobe.core.domain.cells.kinds.org.network.request.store import check_24h_quota
from tests.daemon.org.cell_actor.member_admit.test_member_admit_callback import _close_app
from tests.daemon.org.cell_actor.test_org_cell_actor import ALICE_OWNER, ALICE_UID
from tests.daemon.org.request_binding.test_mailbox_always_open import _set_accept_requests
from tests.daemon.org.request_binding.test_worker_same_account import MAILBOX_ID, _prepare

HOUR = 3_600_000
MARGIN = 30_000


class Desk:
    """One pending request, processed at a clock the test moves."""

    def __init__(self, tmp_path: Path, member_case: str, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(worker, "_now_ms", lambda override: self.now if override is None else override)
        self.state = _prepare(tmp_path, org_stem="group-expiry", member_case=member_case, scope="root")
        self.app, self.mailbox, self.space = self.state["app"], self.state["mailbox"], self.state["directory"]
        self.ports = self.state["ports"]
        self.reachable = True
        seat = self.ports.seat_version

        self.while_asking_the_seat = lambda: None

        def seat_version(**fields: Any) -> Any:
            self.while_asking_the_seat()
            return seat(**fields) if self.reachable else ("AUTHORITY_UNREACHABLE", None)

        self.ports = replace(self.ports, seat_version=seat_version)
        service = self.app.org_request_admission.authority_service()
        service._now = lambda: datetime.fromtimestamp(self.now / 1000, UTC)
        self.ports.issuer._service_factory = lambda: service
        self.seal_error: Exception | None = None
        self.after_seal = lambda: None
        self.app._sidecar_mailbox.mailbox_seal = self._seal
        self.request_id = self.mailbox.item.request_id
        self.mailbox.item = replace(self.mailbox.item, expires_at_ms=int(time.time() * 1000) + 24 * HOUR)
        self.move_to(int(time.time() * 1000))

    def _seal(self, **fields: Any) -> dict[str, str]:
        if self.seal_error is not None:
            raise self.seal_error
        self.state["sealed"].append(fields)
        self.after_seal()
        return {"ciphertext": f"sealed-ciphertext-{len(self.state['sealed'])}"}

    def move_to(self, now: int) -> None:
        self.now = now
        self.app._forwarding_supervisor.now_ms = now
        self.ports.verifier.verified = replace(
            self.ports.verifier.verified, iat_ms=now - 1_000, exp_ms=now + 240_000,
        )

    def process(self) -> dict[str, int]:
        return process_org_mailbox_once(
            home=self.app.mobe_home, fs=self.app._orgfs_runtime.facade, org=self.state["org"], space_id=self.space,
            tailnet_id=self.state["tailnet_id"], ports=self.ports,
            account_generation=lambda: (ALICE_OWNER, ALICE_UID, self.app.user_issuer, 1),
        )

    def assert_fresh_approval(self) -> None:
        assert [row["decision"] for row in self.mailbox.replies] == ["approve"]
        assert self.mailbox.replies[0]["replyCiphertext"] == f"sealed-ciphertext-{len(self.state['sealed'])}"
        assert self.state["sealed"][-1]["binding"]["expiresAtMs"] > self.now

    def later(self, milliseconds: int) -> None:
        self.now += milliseconds

    def expiry(self) -> int:
        record = read_request_record(self.app.mobe_home, self.space, MAILBOX_ID, self.request_id)
        assert record is not None
        return record["grantExpiresAtMs"]

    def operations(self) -> list[str]:
        return [call["operationId"] for call in self.state["invite_calls"]]

    def lose_the_reply(self) -> None:
        reply = self.mailbox.reply_request

        def lost(*_args: Any, **_fields: Any) -> Any:
            raise OSError("reply lost")

        self.mailbox.reply_request = lost
        assert self.process()["deferred"] == 1
        self.mailbox.reply_request = reply


@pytest.fixture
def desk(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    fixture = Desk(tmp_path, request.param, monkeypatch)
    try:
        yield fixture
    finally:
        _close_app(fixture.app)


@pytest.mark.parametrize("desk", ["member"], indirect=True)
def test_a_member_gets_a_valid_credential_after_a_long_seat_outage(desk: Desk) -> None:
    def outage() -> None:
        desk.reachable = False

    desk.after_seal = outage
    assert desk.process()["deferred"] == 1
    desk.after_seal = lambda: None
    desk.move_to(desk.now + 2 * HOUR)
    assert desk.process()["deferred"] == 1
    assert len(desk.state["sealed"]) == 1

    desk.reachable = True
    assert desk.process()["approved"] == 1

    desk.assert_fresh_approval()
    first, second = desk.operations()
    assert first == deterministic_operation_id(desk.space, MAILBOX_ID, desk.request_id)
    assert second != first
    issued = existing_seat_issuances(desk.app.mobe_home, desk.space, desk.state["tailnet_id"], "bob")
    assert {first, second} <= {row["operationId"] for row in issued}
    allowed, _ = check_24h_quota(desk.app.mobe_home, desk.space, now_ms=desk.now, limit=1)
    assert allowed is True
    assert desk.process()["skipped"] == 1


@pytest.mark.parametrize("desk", ["member", "new"], indirect=True)
def test_an_interrupted_issuance_that_ran_out_is_issued_again(desk: Desk) -> None:
    desk.seal_error = TimeoutError("sealing interrupted")
    assert desk.process()["deferred"] == 1
    record = read_request_record(desk.app.mobe_home, desk.space, MAILBOX_ID, desk.request_id)
    assert record is not None and record["state"] == "issuing"
    desk.seal_error = None
    desk.move_to(desk.now + 2 * HOUR)

    assert desk.process()["approved"] == 1

    desk.assert_fresh_approval()
    assert len(set(desk.operations())) == 2


@pytest.mark.parametrize("desk", ["new"], indirect=True)
def test_issuing_again_uses_one_approval_of_the_daily_quota(desk: Desk) -> None:
    desk.ports = replace(desk.ports, max_approvals_per_24h=1)
    desk.lose_the_reply()
    desk.move_to(desk.now + 2 * HOUR)

    assert desk.process()["approved"] == 1

    desk.assert_fresh_approval()
    home, space = desk.app.mobe_home, desk.space
    assert check_24h_quota(home, space, now_ms=desk.now, limit=1)[0] is False
    assert check_24h_quota(home, space, now_ms=desk.now, limit=2)[0] is True


@pytest.mark.parametrize("desk", ["new"], indirect=True)
def test_issuing_again_is_refused_once_requests_are_closed(desk: Desk) -> None:
    desk.lose_the_reply()
    _set_accept_requests(desk.app, desk.space, False)
    desk.move_to(desk.now + 2 * HOUR)

    assert desk.process()["rejected"] == 1

    assert [row["errorCode"] for row in desk.mailbox.replies] == ["org_requests_closed"]
    assert len(desk.operations()) == 1


@pytest.mark.parametrize("desk", ["member"], indirect=True)
def test_a_credential_that_is_still_valid_is_sent_again_unchanged(desk: Desk) -> None:
    desk.lose_the_reply()
    desk.move_to(desk.now + 60_000)

    assert desk.process()["approved"] == 1

    desk.assert_fresh_approval()
    assert len(desk.state["sealed"]) == 1


@pytest.mark.parametrize("desk", ["member"], indirect=True)
@pytest.mark.parametrize(("remaining", "credentials"), [(MARGIN, 1), (MARGIN - 1, 2)])
def test_a_saved_credential_is_sent_only_with_thirty_seconds_left(desk: Desk, remaining: int, credentials: int) -> None:
    desk.lose_the_reply()
    desk.move_to(desk.expiry() - remaining)

    assert desk.process()["approved"] == 1

    desk.assert_fresh_approval()
    assert len(desk.state["sealed"]) == credentials


@pytest.mark.parametrize("desk", ["member"], indirect=True)
@pytest.mark.parametrize(("wait", "in_time"), [(1_000, True), (1_001, False)])
def test_waiting_for_the_seat_counts_against_the_credential(desk: Desk, wait: int, in_time: bool) -> None:
    desk.lose_the_reply()
    desk.move_to(desk.expiry() - MARGIN - 1_000)
    desk.while_asking_the_seat = lambda: desk.later(wait)

    assert desk.process()["approved"] == int(in_time)

    desk.while_asking_the_seat = lambda: None
    if not in_time:
        assert desk.mailbox.replies == []
        desk.move_to(desk.now)
        assert desk.process()["approved"] == 1
    desk.assert_fresh_approval()
    assert len(desk.state["sealed"]) == (1 if in_time else 2)


@pytest.mark.parametrize("desk", ["member"], indirect=True)
@pytest.mark.parametrize(("remaining", "in_time"), [(MARGIN, True), (MARGIN - 1, False)])
def test_a_new_credential_is_checked_again_before_its_first_send(desk: Desk, remaining: int, in_time: bool) -> None:
    def slow() -> None:
        desk.now = desk.state["sealed"][-1]["binding"]["expiresAtMs"] - remaining

    desk.after_seal = slow

    assert desk.process()["approved"] == int(in_time)

    desk.after_seal = lambda: None
    if not in_time:
        assert desk.mailbox.replies == []
        desk.move_to(desk.now)
        assert desk.process()["approved"] == 1
    desk.assert_fresh_approval()
    assert len(desk.state["sealed"]) == (1 if in_time else 2)
