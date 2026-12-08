"""KP-274 and the crash window: a logout replays by ``operationKey`` across generations.

Decisions recorded here instead of inline:

* A real generation change is a new ``OperationService`` and a new gateway (or
  a newly admitted bootstrap runtime) on the same journal and home, with the
  same home binding, host-control and view sessions and a new
  ``transport_generation`` -- the GUI host rebinding to a new daemon.
* KP-274 is pre-existing, so ``test_*_kp274_*`` cases run today's logout (no
  revocation involved in what they assert first) and are red today: the
  same-key replay after the generation change raises
  ``STALE_DAEMON_GENERATION`` or opens a second logout.
* Serving then bootstrap (t257 2026-12-08): after a serving logout the home
  has no owner, so the next real daemon is a bootstrap daemon over the same
  ``state_dir``.  ``ServingHarness`` is given ``home/state``, the bootstrap
  default, so both generations share one journal; the same ``operationKey``
  replayed on the bootstrap side returns the serving receipt and sends no
  second revocation.
* The non-logout control (``auth`` begun in one generation, read in the next)
  keeps ``STALE_DAEMON_GENERATION``; it is green today and must stay green,
  because only logout replay is relaxed (plan, "跨代重放").
* The crash window has two crash points (t257 2026-12-08), each a
  ``SimulatedCrash`` (a ``BaseException``, the process dying) under a dead
  first writer (as the dead-writer test of
  ``tests/daemon/onboarding/application/test_logout_lifecycle.py``), then a
  restart.  ``removal``: the revocation answered and its outcome is durable,
  then removal dies, so the replay reports ``revoked``.  ``revocation``: the
  POST reached the issuer, then the process dies before the outcome is
  written back, so the journal keeps ``attempted``, which projects as
  ``unreachable`` (t1rd ruling 2).  Same-key replay and new-key logout are
  separate tests from fresh crashed states so neither depends on ordering.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.edge.api.request_catalog.onboarding import OnboardingStateError
from mobe.kernel import ipc_errors

from .support import (
    BootstrapHarness,
    CrashAfterRevocation,
    CrashDuringRevocation,
    RevokingIssuer,
    ServingHarness,
    SimulatedCrash,
    bootstrap_home,
    dead_then_restarted,
    seed_serving_home,
    serving_context,
)

LOGOUT_KEY = "logout-key-0000001"


@pytest.fixture(autouse=True)
def empty_owner_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_OWNER", raising=False)


def test_serving_kp274_same_key_replay_after_a_new_generation_returns_the_receipt(
    tmp_path: Path,
) -> None:
    with RevokingIssuer() as issuer:
        seed_serving_home(tmp_path, issuer.issuer)
        first = ServingHarness(tmp_path, issuer, generation="serving-1").logout(LOGOUT_KEY)
        assert first["state"] == "completed"

        restarted = ServingHarness(tmp_path, issuer, generation="serving-2")
        replay = restarted.logout(LOGOUT_KEY)

        assert replay["operationId"] == first["operationId"]
        assert replay["receiptId"] == first["receiptId"]
        assert replay["state"] == "completed"
        assert replay["issuerRevocation"] == first["issuerRevocation"]


def test_serving_same_key_replay_after_a_new_generation_sends_nothing(
    tmp_path: Path,
) -> None:
    with RevokingIssuer() as issuer:
        seed_serving_home(tmp_path, issuer.issuer)
        first = ServingHarness(tmp_path, issuer, generation="serving-1").logout(LOGOUT_KEY)
        assert first["issuerRevocation"] == "revoked"

        replay = ServingHarness(tmp_path, issuer, generation="serving-2").logout(LOGOUT_KEY)

        assert replay["operationId"] == first["operationId"]
        assert replay["issuerRevocation"] == "revoked"
        assert issuer.revoke_count == 1
        assert issuer.refresh_requests == []
        assert issuer.family_revoked is False


def test_bootstrap_kp274_same_key_replay_after_a_new_generation_returns_the_receipt(
    tmp_path: Path,
) -> None:
    with RevokingIssuer() as issuer:
        bootstrap_home(tmp_path)
        first_generation = BootstrapHarness(tmp_path, issuer, generation="generation-1")
        try:
            first_generation.authenticate()
            first = first_generation.logout(LOGOUT_KEY)
            assert first["state"] == "completed"
        finally:
            first_generation.close()

        second_generation = BootstrapHarness(tmp_path, issuer, generation="generation-2")
        try:
            replay = second_generation.logout(LOGOUT_KEY)
        finally:
            second_generation.close()

        assert replay["operationId"] == first["operationId"]
        assert replay["state"] == "completed"
        assert replay["issuerRevocation"] == first["issuerRevocation"]
        assert issuer.revoke_count == (1 if first["issuerRevocation"] == "revoked" else 0)


def test_serving_logout_replays_on_the_next_bootstrap_daemon(tmp_path: Path) -> None:
    with RevokingIssuer() as issuer:
        home = seed_serving_home(tmp_path, issuer.issuer)
        shared_state = home / "state"
        shared_state.mkdir(mode=0o700)
        first = ServingHarness(
            tmp_path, issuer, generation="serving-1", state_dir=shared_state
        ).logout(LOGOUT_KEY)
        assert first["state"] == "completed"

        bootstrap = BootstrapHarness(tmp_path, issuer, generation="generation-2")
        try:
            assert bootstrap.state_dir == shared_state
            replay = bootstrap.logout(LOGOUT_KEY)
        finally:
            bootstrap.close()

        assert replay["operationId"] == first["operationId"]
        assert replay["receiptId"] == first["receiptId"]
        assert replay["state"] == "completed"
        assert replay["issuerRevocation"] == first["issuerRevocation"] == "revoked"
        assert issuer.revoke_count == 1
        assert issuer.refresh_requests == []
        assert issuer.family_revoked is False


def test_non_logout_operations_keep_the_stale_generation_refusal(
    tmp_path: Path,
) -> None:
    from mobe.core.app.onboarding.operations import OperationService

    state = tmp_path / "state" / "onboarding"
    service = OperationService.open(state)
    begun = service.begin_auth(
        serving_context("serving-1"), "login", "login-key-0000001", "op-auth-0001"
    )

    restarted = OperationService.open(state)
    with pytest.raises(OnboardingStateError) as stale:
        restarted.get(serving_context("serving-2"), begun.operation_id)

    assert stale.value.code == ipc_errors.STALE_DAEMON_GENERATION


def _crash(tmp_path: Path, issuer: RevokingIssuer, monkeypatch, point: str):
    seed_serving_home(tmp_path, issuer.issuer)
    restart = dead_then_restarted(monkeypatch)
    seams: dict[str, object] = (
        {"logout_artifacts": CrashAfterRevocation()}
        if point == "removal"
        else {"identity_factory": CrashDuringRevocation}
    )
    crashing = ServingHarness(tmp_path, issuer, generation="serving-1", **seams)
    with pytest.raises(SimulatedCrash):
        crashing.logout(LOGOUT_KEY)
    restart()
    return crashing


@pytest.mark.parametrize(
    ("point", "expected"), [("removal", "revoked"), ("revocation", "unreachable")]
)
def test_crash_window_same_key_replay_returns_the_recorded_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, point: str, expected: str
) -> None:
    with RevokingIssuer() as issuer:
        _crash(tmp_path, issuer, monkeypatch, point)
        assert issuer.revoke_count == 1

        replay = ServingHarness(tmp_path, issuer, generation="serving-2").logout(LOGOUT_KEY)

        assert replay["issuerRevocation"] == expected
        assert replay["loggedOut"] is False
        assert issuer.revoke_count == 1
        assert issuer.refresh_requests == []
        assert issuer.family_revoked is False


@pytest.mark.parametrize("point", ["removal", "revocation"])
def test_crash_window_new_key_logout_skips_revocation_and_removes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    with RevokingIssuer() as issuer:
        crashed = _crash(tmp_path, issuer, monkeypatch, point)
        assert issuer.revoke_count == 1

        result = ServingHarness(tmp_path, issuer, generation="serving-2").logout(
            "logout-key-0000002"
        )

        assert result["state"] == "completed"
        assert result["issuerRevocation"] == "skipped"
        assert not (crashed.home / "secrets" / "login.json").exists()
        assert issuer.revoke_count == 1
        assert issuer.refresh_requests == []
        assert issuer.family_revoked is False
