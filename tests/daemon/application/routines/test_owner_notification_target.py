"""The owner notification target follows the trusted binding, not the display name."""

import json

import pytest

from mobe.identity import OIDC_IDENTITY_MODE
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.support.golden.app import OWNER, OWNER_UID, golden_daemon as golden_daemon

ISSUER = "https://issuer.test"
TARGET = "user:u." + OWNER_UID


@pytest.fixture
def bound_owner(golden_daemon, monkeypatch):
    app = golden_daemon().app
    monkeypatch.setattr(app, "user_issuer", ISSUER)
    path = app.mobe_home / "settings.json"
    settings = json.loads(path.read_text()) if path.exists() else {}
    settings.update(
        owner=OWNER, userId=OWNER_UID, identityMode=OIDC_IDENTITY_MODE, identityIssuer=ISSUER,
        homeAccount={"issuer": ISSUER, "owner": OWNER, "userId": OWNER_UID},
    )
    path.write_text(json.dumps(settings))
    return app, path


def test_prepared_target_follows_the_pinned_subject_not_the_display_name(bound_owner):
    app, path = bound_owner
    assert app._routine_owner_notification_target() == TARGET
    settings = json.loads(path.read_text())
    settings["username"] = "renamed"
    path.write_text(json.dumps(settings))
    assert app._routine_owner_notification_target() == TARGET


@pytest.mark.parametrize("change", ["missing-pin", "wrong-issuer", "wrong-sub", "wrong-owner", "logout"])
def test_lost_binding_never_falls_back_to_a_name_or_cached_uid(bound_owner, change):
    app, path = bound_owner
    assert app._routine_owner_notification_target() == TARGET
    settings = json.loads(path.read_text())
    if change == "missing-pin":
        del settings["homeAccount"]
    elif change == "wrong-issuer":
        settings["homeAccount"]["issuer"] = "https://other.test"
    elif change == "wrong-sub":
        settings["homeAccount"]["userId"] = "ou_" + "b" * 32
    elif change == "wrong-owner":
        settings["homeAccount"]["owner"] = "another-owner"
    else:
        for field in ("owner", "userId", "identityMode", "identityIssuer", "username"):
            settings.pop(field, None)
    path.write_text(json.dumps(settings))
    with pytest.raises(DaemonRequestError) as exc:
        app._routine_owner_notification_target()
    assert exc.value.code == ipc_errors.TARGET_UNRESOLVED
