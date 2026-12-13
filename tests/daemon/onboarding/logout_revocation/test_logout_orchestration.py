"""Logout revokes the issuer refresh first, best effort, on both logout paths.

Decisions recorded here instead of inline:

* Serving: ``ServingHarness`` assembles ``ServingOnboardingGateway`` with
  today's ``identity_factory``/``transport``/``profile_resolver`` seams (plan
  A7: the composition root injects the transport, as for relogin).  The
  issuer comes from ``settings.identityIssuer`` and the client id from the
  profile resolver, as the plan specifies.
* Bootstrap: ``BootstrapHarness`` admits a real ``BootstrapRuntime`` (which
  holds the identity lock continuously) whose identity factory is the real
  credential service with a scripted device flow; the logout goes through
  ``BootstrapOnboardingGateway.logout``.  The revocation must run under the
  lock this process already holds, without deadlock.
* Owner principle: revocation never blocks logout.  Every non-``revoked``
  outcome still completes the logout and deletes ``secrets/login.json``.
* Journal: ``issuerRevocation`` of the logout record is ``attempted`` before
  the POST.  The fake's ``on_revoke`` hook reads the raw journal inside the
  revocation handler and only records; the test body asserts the record.
* No leak: neither the result nor the journal file holds the refresh value.
* Production defaults: the real assemblies inject no transport, identity
  factory or profile resolver.  Two cases build the gateways exactly so and
  assert the revocation still reaches the issuer as the built-in profile's
  client (the isolated home has no ``profile.json``).
* A distant issuer (owner ruling 2026-12-10, after a staging acceptance):
  through its egress proxy the acceptance machine measured 1.66 s for
  discovery and 2.26 s and 3.52 s for the RFC 7009 POST against the staging
  issuer (requests with an empty token; the endpoint answered 400).  Against
  the former 3 s budget that already ran out of time, and the acceptance's
  real logout did answer ``unreachable``; the receipt keeps no reason, so for
  that one logout the cause is inferred, not proven.  What is proven here is
  the mechanism: a revocation whose two issuer requests take 4-5 s in total
  must be ``revoked`` on both logout paths, while each request on its own may
  still be short.  ``_DISTANT_ISSUER`` splits 4.5 s three ways between
  discovery and the POST; in two of them every single request stays under the
  former 3 s, so only their total used to exceed the budget.
* ``unreachable`` in the outcome cases is a 5xx answer to the POST, not a
  delay: a delay would only be ``unreachable`` while it exceeds whatever
  budget the logout grants the revocation, so the case would silently turn
  into ``revoked`` whenever that budget grows.  ``test_service.py`` keeps the
  timeout case with an explicit ``timeout``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from .support import (
    FIRST_REFRESH,
    BootstrapHarness,
    RevokingIssuer,
    ServingHarness,
    bootstrap_home,
    bootstrap_context,
    read_logout_revocations,
    seed_serving_home,
    serving_context,
)

_DISTANT_ISSUER = [(2.0, 2.5), (1.5, 3.0), (0.0, 4.5)]


def _configure(issuer: RevokingIssuer, outcome: str) -> None:
    if outcome == "refused":
        issuer.state.revoke_status_override = 400
    elif outcome == "unreachable":
        issuer.state.revoke_status_override = 503
    elif outcome == "skipped":
        issuer.state.discovery_revocation = "missing"


def _distant(issuer: RevokingIssuer, delays: tuple[float, float]) -> None:
    issuer.state.discovery_delay, issuer.state.revoke_delay = delays


_EXPECTED_COUNT = {"revoked": 1, "refused": 1, "unreachable": 1, "skipped": 0}


@pytest.fixture(autouse=True)
def empty_owner_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_OWNER", raising=False)


def test_serving_logout_revokes_then_removes_the_login(tmp_path: Path) -> None:
    with RevokingIssuer() as issuer:
        home = seed_serving_home(tmp_path, issuer.issuer)
        harness = ServingHarness(tmp_path, issuer)

        result = harness.logout("logout-key-0000001")

        assert result["state"] == "completed"
        assert result["issuerRevocation"] == "revoked"
        assert issuer.revoke_count == 1
        assert issuer.revoke_requests[0]["token"] == FIRST_REFRESH
        assert issuer.family_revoked is False
        assert not (home / "secrets" / "login.json").exists()
        assert FIRST_REFRESH not in repr(result)
        journal_text = (harness.state_dir / "onboarding" / "operations.json").read_text()
        assert FIRST_REFRESH not in journal_text


@pytest.mark.parametrize("outcome", ["refused", "unreachable", "skipped"])
def test_serving_logout_completes_whatever_the_revocation_outcome(
    tmp_path: Path, outcome: str
) -> None:
    with RevokingIssuer() as issuer:
        home = seed_serving_home(tmp_path, issuer.issuer)
        _configure(issuer, outcome)
        harness = ServingHarness(tmp_path, issuer)

        result = harness.logout("logout-key-0000001")

        assert result["state"] == "completed"
        assert result["loggedOut"] is True
        assert result["issuerRevocation"] == outcome
        assert issuer.revoke_count == _EXPECTED_COUNT[outcome]
        assert issuer.refresh_requests == []
        assert not (home / "secrets" / "login.json").exists()


def test_serving_journal_says_attempted_before_the_post(tmp_path: Path) -> None:
    with RevokingIssuer() as issuer:
        seed_serving_home(tmp_path, issuer.issuer)
        harness = ServingHarness(tmp_path, issuer)
        seen: list[list[object]] = []
        issuer.state.on_revoke = lambda: seen.append(
            read_logout_revocations(harness.state_dir)
        )

        result = harness.logout("logout-key-0000001")

        assert seen == [["attempted"]]
        assert result["issuerRevocation"] == "revoked"
        assert read_logout_revocations(harness.state_dir) == ["revoked"]


def test_serving_logout_without_identity_issuer_is_skipped(tmp_path: Path) -> None:
    import json

    with RevokingIssuer() as issuer:
        home = seed_serving_home(tmp_path, issuer.issuer)
        settings = json.loads((home / "settings.json").read_text(encoding="utf-8"))
        settings["identityIssuer"] = ""
        (home / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        harness = ServingHarness(tmp_path, issuer)

        result = harness.logout("logout-key-0000001")

        assert result["issuerRevocation"] == "skipped"
        assert issuer.revoke_count == 0


@pytest.mark.parametrize("delays", _DISTANT_ISSUER)
def test_serving_logout_confirms_a_revocation_from_a_distant_issuer(
    tmp_path: Path, delays: tuple[float, float]
) -> None:
    with RevokingIssuer() as issuer:
        home = seed_serving_home(tmp_path, issuer.issuer)
        _distant(issuer, delays)
        harness = ServingHarness(tmp_path, issuer)

        result = harness.logout("logout-key-0000001")

        assert result["state"] == "completed"
        assert result["loggedOut"] is True
        assert result["issuerRevocation"] == "revoked"
        assert issuer.revoke_count == 1
        assert issuer.revoke_requests[0]["token"] == FIRST_REFRESH
        assert issuer.family_revoked is False
        assert read_logout_revocations(harness.state_dir) == ["revoked"]
        assert not (home / "secrets" / "login.json").exists()


def test_bootstrap_logout_revokes_under_the_held_lock(tmp_path: Path) -> None:
    with RevokingIssuer() as issuer:
        home = bootstrap_home(tmp_path)
        harness = BootstrapHarness(tmp_path, issuer, generation="generation-1")
        try:
            harness.authenticate()
            seen: list[list[object]] = []
            issuer.state.on_revoke = lambda: seen.append(
                read_logout_revocations(harness.state_dir)
            )

            result = harness.logout("bootstrap-logout-001")

            assert result["state"] == "completed"
            assert result["issuerRevocation"] == "revoked"
            assert issuer.revoke_count == 1
            assert seen == [["attempted"]]
            assert not (home / "secrets" / "login.json").exists()
        finally:
            harness.close()


@pytest.mark.parametrize("outcome", ["refused", "unreachable", "skipped"])
def test_bootstrap_logout_completes_whatever_the_revocation_outcome(
    tmp_path: Path, outcome: str
) -> None:
    with RevokingIssuer() as issuer:
        home = bootstrap_home(tmp_path)
        harness = BootstrapHarness(tmp_path, issuer, generation="generation-1")
        try:
            harness.authenticate()
            _configure(issuer, outcome)

            result = harness.logout("bootstrap-logout-001")

            assert result["state"] == "completed"
            assert result["issuerRevocation"] == outcome
            assert issuer.revoke_count == _EXPECTED_COUNT[outcome]
            assert not (home / "secrets" / "login.json").exists()
        finally:
            harness.close()


@pytest.mark.parametrize("delays", _DISTANT_ISSUER)
def test_bootstrap_logout_confirms_a_revocation_from_a_distant_issuer(
    tmp_path: Path, delays: tuple[float, float]
) -> None:
    with RevokingIssuer() as issuer:
        home = bootstrap_home(tmp_path)
        harness = BootstrapHarness(tmp_path, issuer, generation="generation-1")
        try:
            harness.authenticate()
            _distant(issuer, delays)

            result = harness.logout("bootstrap-logout-001")

            assert result["state"] == "completed"
            assert result["loggedOut"] is True
            assert result["issuerRevocation"] == "revoked"
            assert issuer.revoke_count == 1
            assert issuer.family_revoked is False
            assert read_logout_revocations(harness.state_dir) == ["revoked"]
            assert not (home / "secrets" / "login.json").exists()
        finally:
            harness.close()


def test_a_serving_gateway_without_injected_dependencies_sends_nothing(
    tmp_path: Path,
) -> None:
    from mobe.core.app.application.onboarding.account_lifecycle import (
        ServingOnboardingGateway,
    )
    from mobe.core.app.onboarding.operations import OperationService

    with RevokingIssuer() as issuer:
        home = seed_serving_home(tmp_path, issuer.issuer)
        state_dir = tmp_path / "state"
        gateway = ServingOnboardingGateway(
            operations=OperationService.open(state_dir / "onboarding"),
            home=home,
            state_dir=state_dir,
            request_stop=lambda: None,
        )

        result = gateway.logout(
            serving_context(), operation_key="logout-key-0000001", confirm=True
        )

        assert result["issuerRevocation"] == "skipped"
        assert issuer.revoke_count == 0
        assert not (home / "secrets" / "login.json").exists()


def test_a_bootstrap_gateway_without_an_injected_transport_sends_nothing(
    tmp_path: Path,
) -> None:
    from mobe.core.app.application.onboarding.service import (
        BootstrapOnboardingGateway,
    )

    with RevokingIssuer() as issuer:
        home = bootstrap_home(tmp_path)
        harness = BootstrapHarness(tmp_path, issuer, generation="generation-1")
        try:
            harness.authenticate()
            gateway = BootstrapOnboardingGateway(runtime=harness.runtime)

            result = gateway.logout(
                bootstrap_context("generation-1"),
                operation_key="bootstrap-logout-001",
                confirm=True,
            )

            assert result["issuerRevocation"] == "skipped"
            assert issuer.revoke_count == 0
            assert not (home / "secrets" / "login.json").exists()
        finally:
            harness.close()
