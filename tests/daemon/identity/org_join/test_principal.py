"""Principal rules of the org-join port: ``current_principal`` / ``serving_principal``.

Decisions recorded here instead of inline:

* Generation comes from ``mobe.identity.read_login_generation``; a home counts
  as logged in only while ``secrets/login.json`` holds a positive integer
  ``identityGeneration``.  Tests therefore edit that file's JSON directly to
  build the "no generation" shapes.
* Every failing path asserts the exception type, its ``.code``, and that
  neither ``str``, ``repr`` nor ``detail`` carries the refresh token value.
* ``serving_principal`` with no login file is asserted to return
  ``generation=None`` (table: generation taken from ``read_login_generation``).
* ``serving_principal`` takes the daemon's in-memory serving identity as
  ``owner``/``user_id`` (port v2.2): memory is the authority and the disk
  records only confirm it, so every disagreement is ``PrincipalMismatch``.
  ``serve`` passes the identity ``make_home`` wrote unless a test overrides it.
* The wrapper test patches ``bound_user_uid`` on
  ``mobe.core.app.identity.org_join.principal`` (the module named by the
  construction plan) to show the port delegates instead of re-deciding.
"""

from __future__ import annotations

import dataclasses
import json

import pytest
from .support import ISSUER, NOW, REFRESH_TOKEN, default_claims, make_home, make_token
from mobe.identity import IdentityCredential, write_identity_credential

from mobe.core.app.identity.org_join import current_principal, serving_principal
from mobe.core.domain.cells.kinds.org.interface import (
    NotLoggedIn,
    OrgJoinProofError,
    PrincipalMismatch,
    VerifiedPrincipal,
)
from mobe.core.domain.cells.kinds.org.network.join.proof.proof import verify_org_join_id_token

SUB = default_claims()["sub"]
OTHER_SUB = "11111111-2222-4333-8444-555555555555"


def edit_settings(home, mutate):
    path = home / "settings.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    mutate(record)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def edit_login(home, mutate):
    path = home / "secrets" / "login.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    mutate(record)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def drop_key(name):
    return lambda record: record.pop(name)


def set_key(name, value):
    return lambda record: record.__setitem__(name, value)


def set_home_account(**over):
    return lambda record: record["homeAccount"].update(over)


def assert_clean(error):
    for text in (str(error), repr(error), str(getattr(error, "detail", None))):
        assert REFRESH_TOKEN not in text


def assert_refused(call, home, exc):
    with pytest.raises(OrgJoinProofError) as caught:
        call(home)
    assert type(caught.value) is exc
    assert caught.value.code == exc.code
    assert_clean(caught.value)


def test_value_type_is_frozen_and_slotted():
    value = VerifiedPrincipal(ISSUER, "u." + SUB, 3)
    assert [f.name for f in dataclasses.fields(value)] == ["issuer", "uid", "generation"]
    with pytest.raises(dataclasses.FrozenInstanceError):
        value.uid = "u.x"
    assert not hasattr(value, "__dict__")
    assert REFRESH_TOKEN not in repr(value)


def test_current_principal_returns_the_bound_logged_in_member(tmp_path):
    home = make_home(tmp_path, generation=7)
    principal = current_principal(home)
    assert principal == VerifiedPrincipal(ISSUER, "u." + SUB, 7)
    assert type(principal.generation) is int
    assert REFRESH_TOKEN not in repr(principal)


@pytest.mark.parametrize("generation", [1, 7, 4096])
def test_current_principal_generation_is_the_login_generation(tmp_path, generation):
    home = make_home(tmp_path, generation=generation)
    assert current_principal(home).generation == generation


def test_current_principal_keeps_the_settings_issuer_byte_for_byte(tmp_path):
    raw = ISSUER + "/"
    home = make_home(tmp_path, issuer=raw)
    principal = current_principal(home)
    assert principal.issuer == raw
    assert principal.uid == "u." + SUB


def test_current_principal_uid_is_prefixed_user_id_unchanged(tmp_path):
    home = make_home(tmp_path, user_id="ou_" + "z" * 32)
    assert current_principal(home).uid == "u.ou_" + "z" * 32


def drop_login(home):
    (home / "secrets" / "login.json").unlink()


def login_without_generation(home):
    write_identity_credential(
        IdentityCredential(
            version=1,
            issuer=ISSUER,
            refresh_token=REFRESH_TOKEN,
            obtained_at="2026-12-07T00:00:00Z",
            identity_generation=None,
        ),
        home / "secrets" / "login.json",
    )


def corrupt_login(home):
    (home / "secrets" / "login.json").write_text(
        '{"refreshToken": "' + REFRESH_TOKEN + '", ', encoding="utf-8"
    )


NOT_LOGGED_IN = [
    pytest.param(drop_login, id="no-login-file"),
    pytest.param(login_without_generation, id="login-without-generation"),
    pytest.param(corrupt_login, id="login-corrupt"),
    pytest.param(lambda h: edit_login(h, set_key("identityGeneration", 0)), id="generation-zero"),
    pytest.param(lambda h: edit_login(h, set_key("identityGeneration", -3)), id="generation-negative"),
    pytest.param(lambda h: edit_login(h, set_key("identityGeneration", "7")), id="generation-string"),
    pytest.param(lambda h: edit_login(h, set_key("identityGeneration", True)), id="generation-bool"),
    pytest.param(lambda h: edit_login(h, set_key("identityGeneration", 7.0)), id="generation-float"),
    pytest.param(lambda h: edit_settings(h, drop_key("identityMode")), id="settings-no-mode"),
    pytest.param(lambda h: edit_settings(h, drop_key("owner")), id="settings-no-owner"),
    pytest.param(lambda h: edit_settings(h, drop_key("userId")), id="settings-no-user-id"),
    pytest.param(lambda h: edit_settings(h, drop_key("identityIssuer")), id="settings-no-issuer"),
    pytest.param(lambda h: edit_settings(h, set_key("identityMode", "local")), id="settings-mode-local"),
    pytest.param(lambda h: edit_settings(h, set_key("identityMode", "OIDC")), id="settings-mode-case"),
    pytest.param(lambda h: (home_settings(h)).unlink(), id="settings-absent"),
]


def home_settings(home):
    return home / "settings.json"


@pytest.mark.parametrize("break_home", NOT_LOGGED_IN)
def test_current_principal_not_logged_in(tmp_path, break_home):
    home = make_home(tmp_path)
    break_home(home)
    assert_refused(current_principal, home, NotLoggedIn)


PRINCIPAL_MISMATCH = [
    pytest.param(lambda h: edit_settings(h, drop_key("homeAccount")), id="no-home-account"),
    pytest.param(lambda h: edit_settings(h, set_home_account(owner="bob")), id="home-owner-differs"),
    pytest.param(lambda h: edit_settings(h, set_home_account(userId=OTHER_SUB)), id="home-user-differs"),
    pytest.param(
        lambda h: edit_settings(h, set_home_account(issuer="https://other.example.test")),
        id="home-issuer-differs",
    ),
    pytest.param(lambda h: edit_settings(h, set_key("owner", "bob")), id="login-owner-differs"),
    pytest.param(lambda h: edit_settings(h, set_key("userId", OTHER_SUB)), id="login-user-differs"),
    pytest.param(
        lambda h: edit_settings(h, set_key("identityIssuer", "https://other.example.test")),
        id="login-issuer-differs",
    ),
]


@pytest.mark.parametrize("break_home", PRINCIPAL_MISMATCH)
def test_current_principal_mismatch(tmp_path, break_home):
    home = make_home(tmp_path)
    break_home(home)
    assert_refused(current_principal, home, PrincipalMismatch)


def test_current_principal_issuer_differing_only_by_trailing_slash_is_the_same_account(tmp_path):
    home = make_home(tmp_path)
    edit_settings(home, set_key("identityIssuer", ISSUER + "///"))
    principal = current_principal(home)
    assert principal.issuer == ISSUER + "///"
    assert principal.generation == 7


def test_current_principal_is_not_logged_in_before_it_is_a_mismatch(tmp_path):
    home = make_home(tmp_path)
    edit_settings(home, drop_key("homeAccount"))
    drop_login(home)
    assert_refused(current_principal, home, NotLoggedIn)


def test_current_principal_never_returns_none_generation(tmp_path):
    home = make_home(tmp_path)
    assert current_principal(home).generation is not None


def serve(home, *, owner="alice", user_id=None):
    return serving_principal(home, owner=owner, user_id=SUB if user_id is None else user_id)


def test_serving_principal_returns_the_bound_account(tmp_path):
    home = make_home(tmp_path, generation=5)
    principal = serve(home)
    assert principal == VerifiedPrincipal(ISSUER, "u." + SUB, 5)
    assert REFRESH_TOKEN not in repr(principal)


def test_serving_principal_issuer_is_the_settings_value_verbatim(tmp_path):
    raw = ISSUER + "/"
    home = make_home(tmp_path, issuer=raw)
    assert serve(home).issuer == raw


def test_serving_principal_generation_follows_the_login_file(tmp_path):
    home = make_home(tmp_path, generation=5)
    edit_login(home, set_key("identityGeneration", 9))
    assert serve(home).generation == 9


def test_serving_principal_without_login_file_has_no_generation(tmp_path):
    home = make_home(tmp_path)
    drop_login(home)
    principal = serve(home)
    assert principal.uid == "u." + SUB
    assert principal.generation is None


SERVING_MISMATCH = [
    pytest.param(lambda h: edit_settings(h, drop_key("homeAccount")), id="no-home-account"),
    pytest.param(lambda h: edit_settings(h, set_home_account(owner="bob")), id="home-owner-differs"),
    pytest.param(lambda h: edit_settings(h, set_home_account(userId=OTHER_SUB)), id="home-user-differs"),
    pytest.param(
        lambda h: edit_settings(h, set_home_account(issuer="https://other.example.test")),
        id="home-issuer-differs",
    ),
    pytest.param(lambda h: edit_settings(h, set_key("identityMode", "local")), id="mode-not-oidc"),
    pytest.param(lambda h: edit_settings(h, drop_key("userId")), id="no-user-id"),
    pytest.param(lambda h: edit_settings(h, drop_key("owner")), id="no-owner"),
    pytest.param(lambda h: edit_settings(h, drop_key("identityIssuer")), id="no-issuer"),
    pytest.param(lambda h: edit_settings(h, set_key("homeAccount", "not-an-object")), id="home-account-corrupt"),
    pytest.param(lambda h: edit_settings(h, set_home_account(userId="")), id="home-account-empty-user"),
    pytest.param(
        lambda h: home_settings(h).write_text("{not json", encoding="utf-8"), id="settings-corrupt"
    ),
    pytest.param(lambda h: home_settings(h).write_text("[]", encoding="utf-8"), id="settings-not-object"),
    pytest.param(lambda h: home_settings(h).unlink(), id="settings-absent"),
]


@pytest.mark.parametrize("break_home", SERVING_MISMATCH)
def test_serving_principal_mismatch_never_leaks_or_raises_other_types(tmp_path, break_home):
    home = make_home(tmp_path)
    break_home(home)
    assert_refused(serve, home, PrincipalMismatch)


def test_serving_principal_delegates_to_bound_user_uid_when_it_refuses(tmp_path, monkeypatch):
    from mobe.core.app.identity.org_join import principal as principal_module

    home = make_home(tmp_path)
    monkeypatch.setattr(principal_module, "bound_user_uid", lambda *a, **k: None)
    assert_refused(serve, home, PrincipalMismatch)


def test_serving_principal_takes_the_uid_from_bound_user_uid(tmp_path, monkeypatch):
    from mobe.core.app.identity.org_join import principal as principal_module

    seen = []

    def fake(home, owner, user_id, issuer):
        seen.append((owner, user_id, issuer))
        return "u.delegated"

    home = make_home(tmp_path)
    monkeypatch.setattr(principal_module, "bound_user_uid", fake)
    assert serve(home).uid == "u.delegated"
    assert seen == [("alice", SUB, ISSUER)]


def test_serving_uid_equals_a_verified_token_subject_for_the_same_user(tmp_path, keys):
    home = make_home(tmp_path)
    verified = verify_org_join_id_token(make_token(), issuer=ISSUER, keys=keys, now=NOW)
    assert serve(home).uid == verified.uid


def test_serving_uid_differs_from_a_token_of_another_subject(tmp_path, keys):
    home = make_home(tmp_path, user_id=OTHER_SUB)
    verified = verify_org_join_id_token(make_token(), issuer=ISSUER, keys=keys, now=NOW)
    assert serve(home, user_id=OTHER_SUB).uid == "u." + OTHER_SUB
    assert serve(home, user_id=OTHER_SUB).uid != verified.uid


@pytest.mark.parametrize(
    ("owner", "user_id"),
    [("bob", None), ("alice", OTHER_SUB), ("", None), ("alice", "")],
    ids=["memory-owner-differs", "memory-user-differs", "memory-owner-empty", "memory-user-empty"],
)
def test_serving_principal_refuses_when_memory_and_disk_disagree(tmp_path, owner, user_id):
    home = make_home(tmp_path)

    def run(target):
        return serving_principal(
            target, owner=owner, user_id=SUB if user_id is None else user_id
        )

    assert_refused(run, home, PrincipalMismatch)


def test_serving_principal_requires_the_in_memory_identity(tmp_path):
    home = make_home(tmp_path)
    with pytest.raises(TypeError):
        serving_principal(home)
