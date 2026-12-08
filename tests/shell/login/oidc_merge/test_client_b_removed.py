"""The CLI-side OIDC client module no longer exists (step 4).

Decision record: after the merge the credential package's ``OidcClient`` is the
only OIDC client; ``mobe.core.app.login.oidc`` is deleted rather than kept as a
re-export, so importing it fails with ``ModuleNotFoundError`` naming exactly
that module (not a missing dependency of some other module).
"""

from __future__ import annotations

import importlib

import pytest

REMOVED = "mobe.core.app.login.oidc"


def test_the_cli_side_oidc_client_module_is_gone() -> None:
    with pytest.raises(ModuleNotFoundError) as missing:
        importlib.import_module(REMOVED)
    assert missing.value.name == REMOVED
