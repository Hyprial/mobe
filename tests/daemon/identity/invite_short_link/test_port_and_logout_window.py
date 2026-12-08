"""The port surface, and the R2 window between a serving logout and a refresh.

Decisions recorded here instead of inline:

* The port gains ``mint_invite_short_link`` and still has no
  ``refresh_access_token`` (ruling (B): daemon code never obtains an access
  token); the second half is green today and stays a control.
* L2 (plan step5 §3) deletes the CLI refresh wrappers that had no caller after
  L1: ``IdentityCredentialService.refresh_access_token`` and
  ``mobe.core.app.login.flow``'s ``refresh_access_token``, ``_require_issuer``
  and ``REFRESH_LOCK_TIMEOUT_SECONDS``.  The guards check the attributes and
  scan ``src`` with ``ast`` for a definition of that name, because decision
  headers and the T11 patterns still spell it.
* R2 (plan §2.5): a serving logout deletes ``secrets/login.json`` without the
  identity lock.  The deterministic interleave is the delete while the token
  request is in flight (``token_delay``); the write-back's compare then sees
  the credential gone and must not write a post-logout credential.  The mint
  is today's control (green): it refuses with ``PrincipalMismatch
  ("identity-changed")``, the ``CREDENTIAL_WRITE_CONFLICT`` mapping, which
  wins over the kept intent.  The short link is the red case with the same
  precedence: ``SHORT_LINK_IDENTITY_CHANGED``, not ``RELOGIN_REQUIRED``, and
  no ``/j`` POST.  The micro-window between the compare and the write has no
  seam and is not covered.
"""

from __future__ import annotations

import ast
import threading
from pathlib import Path

from .support import (
    FIRST_REFRESH,
    JServer,
    MintingIssuer,
    assert_reason,
    login_path,
    mint,
    seed_home,
    require_short_link_port,
    short_link,
)


def test_the_credential_port_offers_the_short_link_mint() -> None:
    from mobe.identity import IdentityCredentialPort, IdentityCredentialService

    assert callable(getattr(IdentityCredentialService(), "mint_invite_short_link", None))
    assert hasattr(IdentityCredentialPort, "mint_invite_short_link")


def test_control_the_credential_port_still_offers_no_access_token() -> None:
    from mobe.identity import IdentityCredentialPort

    assert not hasattr(IdentityCredentialPort, "refresh_access_token")


def test_the_credential_service_has_no_cli_refresh_wrapper() -> None:
    from mobe.identity import IdentityCredentialService

    assert not hasattr(IdentityCredentialService, "refresh_access_token")


def test_the_login_flow_module_has_no_refresh_wrapper() -> None:
    import mobe.core.app.login.flow as flow

    for name in ("refresh_access_token", "_require_issuer", "REFRESH_LOCK_TIMEOUT_SECONDS"):
        assert not hasattr(flow, name), name


def test_src_defines_no_refresh_access_token() -> None:
    root = Path(__file__).resolve().parents[4] / "src"
    defined = [
        f"{path.relative_to(root)}:{node.lineno}"
        for path in sorted(root.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "refresh_access_token"
    ]
    assert defined == []


def _logout_during_refresh(issuer: MintingIssuer, home: Path, call) -> object:
    from mobe.identity import remove_logout_artifacts

    issuer.state.token_delay = 0.5
    outcome: dict[str, object] = {}

    def body() -> None:
        try:
            outcome["result"] = call()
        except Exception as error:
            outcome["result"] = error

    worker = threading.Thread(target=body)
    worker.start()
    issuer.wait_for_requests(1)
    assert "secrets/login.json" in remove_logout_artifacts(home)
    worker.join(20)
    assert not worker.is_alive()
    assert issuer.received == [FIRST_REFRESH]
    assert not login_path(home).exists()
    return outcome["result"]


def test_control_a_mint_in_flight_does_not_rewrite_a_logged_out_credential(
    tmp_path: Path,
) -> None:
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        result = _logout_during_refresh(
            issuer, home, lambda: mint(home, issuer=issuer.issuer, keys=issuer.keys())
        )
    from mobe.core.domain.cells.kinds.org.interface import PrincipalMismatch

    assert isinstance(result, PrincipalMismatch), repr(result)
    assert result.detail == "identity-changed"


def test_r2_a_short_link_in_flight_does_not_rewrite_a_logged_out_credential(
    tmp_path: Path,
) -> None:
    require_short_link_port()
    with MintingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        result = _logout_during_refresh(
            issuer, home, lambda: short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)
        )
        assert j.posted() == []
    assert_reason(result, "SHORT_LINK_IDENTITY_CHANGED")
