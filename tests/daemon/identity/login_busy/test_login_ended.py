"""A login that can never be renewed again is remembered, so nobody has to ask again and the GUI can say so (#2671).

The clients are the real ones, with the wire contract and the clock they have in the daemon: only then do the
registry and the mailbox share one memory, which is also what ``login_expired`` reads.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.app.application.onboarding.service import ServingOnboardingGateway
from mobe.core.app.onboarding.operations import OperationService
from mobe.core.domain.cells.kinds.user.onboarding.credentials.mailbox import auth
from mobe.core.domain.cells.kinds.user.onboarding.credentials.oidc import OidcClient
from mobe.core.edge.api.request_catalog.onboarding import CallContext, Surface
from mobe.identity import IdentityCredentialService, MailboxUnavailable

from ..org_registry.support import make_registry_claim_port
from .support import Issuer, busy, intent, mailbox_port, ORG
from .test_busy_answer import TRANSPORTS, fail, unreachable_after_lookup

login_expired = IdentityCredentialService.login_expired
SERVING = CallContext(
    surface=Surface("home-binding", "host-control", "view", "serving-1"), phase="serving", caller="local-gui", owner=None,
)
ENDED = {
    "refused": ((400, b'{"error": "invalid_grant"}', {}), "refresh-refused"),
    "server-error": ((500, b"{}", {}), "relogin-required"),
    "refused-without-reason": ((400, b"", {}), "relogin-required"),
    "lost-answer": ((0, b"", {}), "relogin-required"),
}


@pytest.fixture(autouse=True)
def no_earlier_memory() -> None:
    """The memory goes by directory, and a test may get the directory name of one that passed and was removed."""

    auth._homes.clear()


@pytest.fixture
def lookups(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    seen: list[object] = []
    discover = OidcClient.fetch_endpoints

    def counted(self, *args, **kwargs):
        seen.append(args)
        return discover(self, *args, **kwargs)

    monkeypatch.setattr(OidcClient, "fetch_endpoints", counted)
    return seen


@pytest.mark.parametrize("how", ENDED)
def test_an_ended_login_is_known_and_asked_about_only_once(tmp_path: Path, how: str, lookups: list[object]) -> None:
    answer, reason = ENDED[how]
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        registry, mailbox = make_registry_claim_port(home, issuer=issuer.url), mailbox_port(home, issuer)
        assert not login_expired(home)
        issuer.answers = [answer]
        assert fail(lambda: registry.list_orgs(timeout=5)).detail == reason
        assert login_expired(home)
        for _ in range(5):
            for call in (lambda: registry.list_orgs(timeout=5), lambda: mailbox.create_mailbox(ORG, timeout=5)):
                error = fail(call)
                assert (error.code, error.detail, error.step) == ("NOT_LOGGED_IN", reason, "token")
        assert (len(issuer.token_calls), len(lookups)) == (1, 1)


@pytest.mark.parametrize("how", ENDED)
def test_a_new_sign_in_ends_it_without_a_restart(tmp_path: Path, how: str) -> None:
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        old = make_registry_claim_port(home, issuer=issuer.url)
        issuer.answers = [ENDED[how][0]]
        fail(lambda: old.list_orgs(timeout=5))
        issuer.sign_in(home)
        assert not login_expired(home)
        new = make_registry_claim_port(home, issuer=issuer.url, generation=2)
        assert new.list_orgs(timeout=5) == ()
        assert not login_expired(home)
        new._tokens._tokens.cache.clear()
        issuer.answers = [ENDED[how][0]]
        fail(lambda: new.list_orgs(timeout=5))
        assert login_expired(home)
        assert {known.generation for known in new._tokens._tokens.ended} == {2}, "an older login is forgotten"


def test_a_refresh_cut_off_by_an_earlier_process_is_found_without_a_request(
    tmp_path: Path, lookups: list[object],
) -> None:
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        issuer.answers = [(0, b"", {})]
        fail(lambda: make_registry_claim_port(home, issuer=issuer.url).list_orgs(timeout=5))
        auth._homes.pop(home.absolute(), None)
        assert not login_expired(home), "a new process has no memory of it"
        registry = make_registry_claim_port(home, issuer=issuer.url)
        assert fail(lambda: registry.list_orgs(timeout=5)).detail == "relogin-required"
        assert login_expired(home)
        assert (len(issuer.token_calls), len(lookups)) == (1, 1)


def test_a_running_refresh_is_not_an_ended_login(tmp_path: Path) -> None:
    seen: list[tuple[bool, bool]] = []
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        registry = make_registry_claim_port(home, issuer=issuer.url)
        issuer.answers = [lambda: seen.append((intent(home).exists(), login_expired(home)))]
        assert registry.list_orgs(timeout=5) == ()
        assert seen == [(True, False)]
        assert not login_expired(home)


def test_a_failure_that_can_pass_is_not_an_ended_login(tmp_path: Path) -> None:
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        registry = make_registry_claim_port(home, issuer=issuer.url)
        issuer.answers = [busy("0")]
        assert fail(lambda: registry.list_orgs(timeout=5)).detail == "login-busy"
        assert not login_expired(home)

        other = issuer.home(tmp_path, "two")
        registry = make_registry_claim_port(other, issuer=issuer.url)
        intent(other).write_text("unreadable", encoding="utf-8")
        assert fail(lambda: registry.list_orgs(timeout=5)).detail == "relogin-required"
        assert not login_expired(other)
        intent(other).unlink()
        assert registry.list_orgs(timeout=5) == ()


@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize("how", ("refused", "no-address"))
def test_a_refresh_that_never_connects_does_not_end_the_login(
    tmp_path: Path, transport: str, how: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A mailbox can use the same login once the token endpoint is reachable again."""

    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        mailbox = mailbox_port(home, issuer, TRANSPORTS[transport](home))
        with monkeypatch.context() as network:
            unreachable_after_lookup(network, how)
            with pytest.raises(MailboxUnavailable) as caught:
                mailbox.create_mailbox(ORG, timeout=5)
        assert (caught.value.detail, caught.value.step) == ("issuer-unreachable", "token")
        assert issuer.token_calls == []
        assert not login_expired(home)

        assert mailbox.create_mailbox(ORG, timeout=5).mailbox_id
        assert len(issuer.token_calls) == 1
        assert not login_expired(home)


def test_the_account_status_says_it_while_the_account_stays_signed_in(tmp_path: Path) -> None:
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        gateway = ServingOnboardingGateway(
            operations=OperationService.open(tmp_path / "operations"), home=home, state_dir=tmp_path / "state",
        )
        registry = make_registry_claim_port(home, issuer=issuer.url)
        assert registry.list_orgs(timeout=5) == ()
        before = gateway.status(SERVING)
        assert before["authenticated"] is True
        assert "loginExpired" not in before
        registry._tokens._tokens.cache.clear()
        issuer.answers = [(400, b'{"error": "invalid_grant"}', {})]
        fail(lambda: registry.list_orgs(timeout=5))
        assert gateway.status(SERVING) == before | {"loginExpired": True}
        issuer.sign_in(home)
        assert "loginExpired" not in gateway.status(SERVING)
