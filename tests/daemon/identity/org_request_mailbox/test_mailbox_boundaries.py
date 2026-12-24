"""T11 resident boundary, credential port hygiene, and composition-root factory tests."""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from mobe.core.app.daemon_wiring import org_request_mailbox_factory
from mobe.core.domain.cells.kinds.user.interface import MailboxCapabilityMissing
from mobe.core.domain.cells.kinds.user.onboarding.credentials.mailbox import capability
from mobe.identity import (
    IdentityCredentialPort,
    IdentityCredentialService,
)
from mobe.identity.interface import MailboxPrincipal, OrgRequestMailboxPort

from .support import (
    ORG_ID,
    OWNER,
    UID,
    FakeBetterAuthMailboxServer,
    FakeMailboxWireContract,
    seed_bound_home,
)


def test_resident_port_methods_accept_no_url_transport_or_credentials() -> None:
    forbidden = {
        "url",
        "issuer",
        "transport",
        "token",
        "access_token",
        "refresh_token",
        "capability",
        "headers",
        "meta",
        "body",
        "request_jwt",
    }
    for name in (
        "create_mailbox",
        "lookup_mailbox_for_org",
        "local_mailboxes",
        "holds_mailbox",
        "post_request",
        "read_request",
        "list_requests",
        "reply_request",
        "close_mailbox",
        "forget_mailbox_capability",
    ):
        method = getattr(OrgRequestMailboxPort, name)
        params = set(inspect.signature(method).parameters)
        assert not (params & forbidden), (name, params & forbidden)
        for param in inspect.signature(method).parameters.values():
            assert param.kind != inspect.Parameter.VAR_KEYWORD, (name, param.name)

    post_params = set(inspect.signature(OrgRequestMailboxPort.post_request).parameters)
    assert {"self", "mailbox_id", "device_public_key", "nonce", "timeout"} == post_params


def test_identity_credential_port_keeps_refresh_hidden_and_requires_transport(
    tmp_path: Path,
) -> None:
    assert callable(getattr(IdentityCredentialPort, "create_org_request_mailbox", None))
    assert callable(getattr(IdentityCredentialService, "create_org_request_mailbox", None))
    assert not hasattr(IdentityCredentialPort, "refresh_access_token")
    with pytest.raises(TypeError):
        IdentityCredentialService().create_org_request_mailbox(
            tmp_path,
            resolve_principal=lambda: MailboxPrincipal(
                issuer="https://issuer.example", uid=UID, owner=OWNER
            ),
        )


def test_composition_root_factory_holds_transport_and_builds_working_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    with FakeBetterAuthMailboxServer() as server:
        home = seed_bound_home(tmp_path, server.issuer, owner=OWNER, uid=UID)
        port = org_request_mailbox_factory(
            home,
            lambda: MailboxPrincipal(
                issuer=server.issuer, uid=UID, owner=OWNER, generation=1
            ),
            wire_contract=FakeMailboxWireContract(),
        )
        created = port.create_mailbox(ORG_ID)
        assert created.mailbox_id == "mbx-1"
        assert created.issuer == server.issuer
        assert port.lookup_mailbox_for_org(ORG_ID) == created
        assert port.holds_mailbox("mbx-1") is True
        assert port.holds_mailbox("mbx-other") is False
        [credential] = (home / "secrets" / "org-mailboxes").glob("*.json")
        with monkeypatch.context() as patched:
            patched.setattr(capability, "read_private_file", _temporarily_unreadable)
            with pytest.raises(MailboxCapabilityMissing) as unknown:
                port.holds_mailbox("mbx-1")
            assert unknown.value.detail == "capability-unreadable"
        credential.write_text("{broken", encoding="utf-8")
        assert port.holds_mailbox("mbx-1") is False


def _temporarily_unreadable(*_args: object, **_options: object) -> object:
    raise PermissionError("temporarily unreadable")


def test_t11_resident_scan_remains_clean_with_mailbox_wiring() -> None:
    from tests.shell.login.device.test_boundaries import (
        _SRC_ROOT,
        _daemon_credential_sources,
        _identity_credential_offenders,
    )

    sources = _daemon_credential_sources(_SRC_ROOT / "mobe")
    assert _identity_credential_offenders(sources) == {}
