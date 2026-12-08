"""The mint shares the KP-270/271 single flight with the CLI refresh entry.

Decisions recorded here instead of inline:

* The mint starts first and the CLI ``refresh_access_token`` starts once the
  issuer has seen the mint's request; the CLI side waiting on the identity
  lock is already covered by the KP tests, so the order does not depend on an
  unspecified lock bound inside the mint.
"""

from __future__ import annotations

import threading
from pathlib import Path

from .support import (
    ACCESS_PREFIX,
    FIRST_REFRESH,
    REFRESH_PREFIX,
    UID,
    MintingIssuer,
    cli_refresh,
    local_refresh,
    mint,
    seed_home,
)


def test_mint_and_cli_refresh_send_different_tokens(tmp_path: Path) -> None:
    from mobe.identity import IdentityCredentialService

    assert callable(IdentityCredentialService().mint_org_join_proof)
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_delay = 0.5
        outcomes: dict[str, object] = {}

        def run_mint() -> None:
            try:
                outcomes["mint"] = mint(home, issuer=issuer.issuer, keys=issuer.keys())
            except Exception as error:
                outcomes["mint"] = error

        def run_cli() -> None:
            try:
                outcomes["cli"] = cli_refresh(issuer, home)
            except Exception as error:
                outcomes["cli"] = error

        minting = threading.Thread(target=run_mint)
        minting.start()
        issuer.wait_for_requests(1)
        refreshing = threading.Thread(target=run_cli)
        refreshing.start()
        minting.join(15)
        refreshing.join(15)

        received = issuer.received
        assert received == [FIRST_REFRESH, REFRESH_PREFIX + "1"]
        assert len(set(received)) == 2
        assert issuer.state.family_revoked is False
        proof = outcomes["mint"]
        assert not isinstance(proof, Exception), repr(proof)
        assert proof.principal.uid == UID
        assert outcomes["cli"] == ACCESS_PREFIX + "2"
        assert local_refresh(home) == issuer.current == REFRESH_PREFIX + "2"
