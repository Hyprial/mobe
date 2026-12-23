"""A short operation may stop waiting without cancelling a shared token exchange."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from mobe.identity import (
    HttpTransport,
    IdentityCredentialService,
    MailboxPrincipal,
)
from mobe.core.domain.cells.kinds.user.interface import (
    MailboxUnavailable,
    OrgRegistryNotLoggedIn,
    OrgRegistryUnavailable,
)

from .support import OWNER, UID, FakeBetterAuthOrgRegistryServer, make_registry_claim_port, seed_bound_home


def _mailbox(home, server):
    server.state.registry_routes["POST", "/api/auth/mobe/org-request/mailbox"] = (
        201, {"capability": "mbc_" + "a" * 43, "mailboxId": "b" * 22, "createdAt": 1},
    )
    return IdentityCredentialService().create_org_request_mailbox(
        home, transport=HttpTransport(),
        resolve_principal=lambda: MailboxPrincipal(server.issuer, UID, OWNER, 1),
    )


@pytest.mark.parametrize("short_registry", [True, False])
def test_short_waiter_cannot_interrupt_shared_refresh(tmp_path: Path, short_registry: bool):
    with FakeBetterAuthOrgRegistryServer() as server, ThreadPoolExecutor(max_workers=2) as pool:
        home = seed_bound_home(tmp_path, server.issuer)
        registry = make_registry_claim_port(home, issuer=server.issuer)
        mailbox = _mailbox(home, server)
        entered, release = Event(), Event()

        def pause_token():
            entered.set()
            assert release.wait(6)

        server.state.before_token_response = pause_token
        org = "12345678-1234-4234-8234-123456789abc"

        def create(timeout):
            return mailbox.create_mailbox(org, timeout=timeout)

        def listing(timeout):
            return registry.list_orgs(timeout=timeout)

        short, long = (listing, create) if short_registry else (create, listing)
        try:
            first = pool.submit(short, 0.6)
            assert entered.wait(3)
            second = pool.submit(long, 5.0)
            with pytest.raises(OrgRegistryUnavailable if short_registry else MailboxUnavailable) as failure:
                first.result(timeout=3)
            assert failure.value.detail == "timeout"
            assert not server.state.registry_requests
            assert not second.done()
        finally:
            release.set()
        second.result(timeout=5)
        assert len(server.state.registry_requests) == 1
        assert not (home / "secrets" / "refresh-intent.json").exists()
        assert listing(3.0) == ()
        assert len(server.state.token_requests) == 1
        assert len(server.state.registry_requests) == 2


@pytest.mark.parametrize(("ttl", "initial"), [(300, 180), (120, 0)])
def test_active_session_refreshes_without_delaying_short_calls_across_two_cycles(
    tmp_path: Path, ttl: int, initial: int,
):
    with FakeBetterAuthOrgRegistryServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        registry = make_registry_claim_port(home, issuer=server.issuer)
        mailbox = _mailbox(home, server)
        now = 0
        registry._tokens._clock = mailbox._tokens._clock = lambda: now
        server.state.access_token_ttl = ttl
        assert registry.list_orgs() == ()
        for cycle in range(2):
            entered, release = Event(), Event()

            def delay():
                entered.set()
                assert release.wait(8)

            server.state.before_token_response = delay
            now += initial
            assert registry.list_orgs(timeout=2) == ()
            assert len(server.state.token_requests) == cycle + 1
            now += 60
            try:
                assert registry.list_orgs(timeout=2) == ()
                assert entered.wait(2)
                mailbox.create_mailbox("12345678-1234-4234-8234-123456789abc", timeout=2)
                assert len(server.state.token_requests) == cycle + 2
                sent = len(server.state.registry_requests)
                now += 45
                with pytest.raises(OrgRegistryUnavailable) as expired:
                    registry.list_orgs(timeout=0.25)
                assert (expired.value.step, expired.value.detail) == ("token", "timeout")
                assert len(server.state.registry_requests) == sent
                assert len(server.state.token_requests) == cycle + 2
            finally:
                release.set()
            assert registry.list_orgs(timeout=3) == ()
            assert len(server.state.registry_requests) == sent + 1
            assert len(server.state.token_requests) == cycle + 2
            assert not (home / "secrets" / "refresh-intent.json").exists()


@pytest.mark.parametrize("status", [400, 503])
def test_early_refresh_failure_cannot_hide_required_relogin(tmp_path: Path, status: int):
    with FakeBetterAuthOrgRegistryServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        registry = make_registry_claim_port(home, issuer=server.issuer)
        now = 0
        registry._tokens._clock = lambda: now
        server.state.access_token_ttl = 300
        assert registry.list_orgs() == ()
        server.state.fail_token_status = status
        now = 240
        assert registry.list_orgs(timeout=2) == ()
        shared = registry._tokens._tokens
        with shared.guard:
            pending = list(shared.refreshing.values())
        for flight in pending:
            assert flight.future.exception(timeout=3) is not None
        assert len(server.state.token_requests) == 2
        with pytest.raises(OrgRegistryNotLoggedIn):
            registry.list_orgs(timeout=2)
        assert len(server.state.registry_requests) == 2
        assert (home / "secrets" / "refresh-intent.json").exists() is (status == 503)
        assert len(server.state.token_requests) == 2


def test_definitive_throttle_does_not_block_the_whole_login(tmp_path: Path):
    with FakeBetterAuthOrgRegistryServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        registry = make_registry_claim_port(home, issuer=server.issuer)
        server.state.fail_token_status = 429
        server.state.fail_token_body = {"error": "temporarily_unavailable"}
        with pytest.raises(OrgRegistryNotLoggedIn):
            registry.list_orgs()
        server.state.fail_token_status = None
        assert registry.list_orgs() == ()
        assert len(server.state.token_requests) == 2


def test_new_login_clears_rejected_grant_without_replaying(tmp_path: Path):
    from mobe.identity import IdentityCredential, write_identity_credential
    from mobe.core.domain.cells.kinds.user.interface import OrgRegistryPrincipalMismatch

    with FakeBetterAuthOrgRegistryServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        registry = make_registry_claim_port(home, issuer=server.issuer)
        server.state.fail_token_status = 400
        with pytest.raises(OrgRegistryNotLoggedIn):
            registry.list_orgs()
        server.state.fail_token_status = None
        with pytest.raises(OrgRegistryNotLoggedIn):
            registry.list_orgs()
        assert len(server.state.token_requests) == 1
        write_identity_credential(
            IdentityCredential(
                version=1, issuer=server.issuer, refresh_token="new-test-credential",
                obtained_at="2026-12-17T00:00:00+00:00", identity_generation=2,
            ),
            home / "secrets" / "login.json",
        )
        with pytest.raises(OrgRegistryPrincipalMismatch):
            registry.list_orgs()
        new = make_registry_claim_port(home, issuer=server.issuer, generation=2)
        assert new.list_orgs() == ()
        assert len(server.state.token_requests) == 2


def test_unauthorized_old_token_joins_pending_refresh_without_replaying_the_call(tmp_path: Path):
    with FakeBetterAuthOrgRegistryServer() as server, ThreadPoolExecutor(max_workers=1) as pool:
        home = seed_bound_home(tmp_path, server.issuer)
        registry = make_registry_claim_port(home, issuer=server.issuer)
        now = 0
        registry._tokens._clock = lambda: now
        server.state.access_token_ttl = 300
        assert registry.list_orgs() == ()
        entered, release = Event(), Event()

        def delay():
            entered.set()
            assert release.wait(6)

        server.state.before_token_response = delay
        server.state.active_tokens.clear()
        now = 240
        try:
            short = pool.submit(registry.list_orgs, timeout=0.7)
            assert entered.wait(3)
            with pytest.raises(OrgRegistryUnavailable) as error:
                short.result(timeout=3)
            assert error.value.detail == "timeout"
            assert len(server.state.registry_requests) == 2
            assert len(server.state.token_requests) == 2
        finally:
            release.set()
        assert registry.list_orgs(timeout=3) == ()
        assert len(server.state.registry_requests) == 3
        assert len(server.state.token_requests) == 2
