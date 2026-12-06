"""Synthetic OIDC account bindings for the isolated grant fixtures."""

from collections.abc import Callable
from functools import partial
from pathlib import Path
from types import SimpleNamespace

from mobe.core.app.application import DaemonApplication
from mobe.identity import HomeBinding, OIDC_IDENTITY_MODE, write_settings_identity

ISSUER = "https://issuer.example.test"
SUBJECTS = {"alice": "ou_" + "a" * 32, "bob": "ou_" + "b" * 32, "carol": "ou_" + "c" * 32}


def bound_grantor(home: Path, owner: str) -> Callable[[str], tuple[str, str] | None]:
    serving = SimpleNamespace(mobe_home=home, owner=owner, user_id=SUBJECTS[owner], user_issuer=ISSUER)
    return partial(DaemonApplication._bound_grantor, serving)


def pin_account(home: Path, owner: str) -> None:
    sub = SUBJECTS[owner]
    write_settings_identity(
        owner, mode=OIDC_IDENTITY_MODE, issuer=ISSUER, user_id=sub,
        home_account=HomeBinding(ISSUER, sub, owner), mobe_home=home,
    )
