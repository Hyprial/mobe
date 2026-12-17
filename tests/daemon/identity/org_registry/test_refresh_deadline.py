"""A short operation may stop waiting without cancelling a shared token exchange."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from mobe.identity import (
    HttpTransport,
    IdentityCredentialService,
    MailboxPrincipal,
    MailboxUnavailable,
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
