"""``JoinProof`` shape, secret hygiene of the mint, and the credential port.

Decisions recorded here instead of inline:

* Shape approved by t1rd (2026-12-07): the only way to the token bytes is
  ``write_to(sink)``, once; a second call raises ``ProofConsumed``.  ``sink``
  is taken to be a binary writable with ``write(bytes)`` (``io.BytesIO``).
* No value accessor, no ``__bytes__``; ``str``/``repr`` and every value
  reachable through ``vars``/``__slots__`` must not contain the token.  These
  negative checks share a test with a successful mint so they cannot pass
  vacuously while the mint is missing.
* Every failure path's ``str``/``repr``/``detail``/``args`` and every DEBUG log
  record (success and failure) must not contain the ``id_token``, any refresh
  or access value, or the issuer's error body (5xx HTML and the OAuth
  4xx `error_description`, matched by an inner marker).
* ``IdentityCredentialPort`` gains ``mint_org_join_proof`` and never
  ``refresh_access_token``; both checks sit in one test.
"""

from __future__ import annotations

import io
import logging
import socket
from pathlib import Path

import pytest

from .support import (
    BODY_MARKERS,
    OTHER_KID,
    OTHER_SUB,
    OTHER_UID,
    REFRESH_PREFIX,
    UID,
    IdTokenShape,
    MintingIssuer,
    keys_provider,
    mint,
    org_errors,
    seed_home,
)

_ACCESSORS = ("token", "id_token", "value", "raw", "jwt", "bytes", "secret")


def _reachable_values(proof) -> list[object]:
    values: list[object] = []
    if hasattr(proof, "__dict__"):
        values.extend(vars(proof).values())
    for klass in type(proof).__mro__:
        slots = getattr(klass, "__slots__", ())
        for name in (slots,) if isinstance(slots, str) else slots:
            if hasattr(proof, name):
                values.append(getattr(proof, name))
    return values


def _contains(value: object, needle: str) -> bool:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return needle.encode("utf-8") in bytes(value)
    return needle in str(value) or needle in repr(value)


def test_write_to_hands_out_the_token_exactly_once(tmp_path: Path) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        proof = mint(home, issuer=issuer.issuer, keys=issuer.keys())
        token = issuer.issued_id_tokens[-1]

        sink = io.BytesIO()
        written = proof.write_to(sink)
        assert sink.getvalue() == token.encode("utf-8")
        assert written == len(token.encode("utf-8"))

        again = io.BytesIO()
        with pytest.raises(org.ProofConsumed):
            proof.write_to(again)
        assert again.getvalue() == b""


def test_proof_offers_no_other_way_to_the_token(tmp_path: Path) -> None:
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        proof = mint(home, issuer=issuer.issuer, keys=issuer.keys())
        token = issuer.issued_id_tokens[-1]

        for name in _ACCESSORS:
            assert not hasattr(proof, name), name
        assert not hasattr(proof, "__bytes__")
        with pytest.raises(TypeError):
            bytes(proof)
        assert token not in str(proof)
        assert token not in repr(proof)
        for value in _reachable_values(proof):
            assert not _contains(value, token)
        for secret in issuer.secrets():
            assert secret not in repr(proof)



def test_proof_exposes_only_the_principal_and_the_frame_writer(tmp_path: Path) -> None:
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        proof = mint(home, issuer=issuer.issuer, keys=issuer.keys())

        public = sorted(name for name in dir(proof) if not name.startswith("__"))
        assert public == ["principal", "write_to"]
        sink = io.BytesIO()
        assert proof.write_to(sink) == len(issuer.issued_id_tokens[-1].encode("utf-8"))


def test_mint_requires_the_transport_from_the_composition_root(tmp_path: Path) -> None:
    from mobe.identity import IdentityCredentialService

    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        with pytest.raises(TypeError):
            IdentityCredentialService().mint_org_join_proof(
                home, issuer=issuer.issuer, uid=UID, keys=issuer.keys()
            )
        assert issuer.received == []

def _refusal(org, name, home, fake, **kw):
    kw.setdefault("issuer", fake.issuer)
    kw.setdefault("keys", fake.keys())
    with pytest.raises(getattr(org, name)) as refused:
        mint(home, **kw)
    return refused.value


def _no_credential(org, issuer, home):
    (home / "secrets" / "login.json").unlink()
    return [_refusal(org, "NotLoggedIn", home, issuer)]


def _unreadable_credential(org, issuer, home):
    (home / "secrets" / "login.json").write_text("{not json", encoding="utf-8")
    return [_refusal(org, "NotLoggedIn", home, issuer)]


def _refused(org, issuer, home):
    issuer.state.active = REFRESH_PREFIX + "elsewhere"
    return [_refusal(org, "NotLoggedIn", home, issuer) for _ in range(2)]


def _lost_answer(org, issuer, home):
    issuer.state.drop_responses = 1
    return [
        _refusal(org, "NotLoggedIn", home, issuer),
        _refusal(org, "NotLoggedIn", home, issuer),
    ]


def _server_error(org, issuer, home):
    issuer.state.token_status_override = 502
    return [_refusal(org, "NotLoggedIn", home, issuer)]


def _discovery_down(org, issuer, home):
    issuer.state.discovery_down = True
    return [_refusal(org, "IssuerUnavailable", home, issuer)]


def _unreachable(org, issuer, home):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed = f"http://127.0.0.1:{probe.getsockname()[1]}"
    target = seed_home(home.parent / "unreachable", closed)
    return [
        _refusal(
            org, "IssuerUnavailable", target, issuer,
            issuer=closed, keys=keys_provider(closed), timeout=3.0,
        )
    ]


def _lock_busy(org, issuer, home):
    from mobe.identity import IdentityTransactionLock

    with IdentityTransactionLock.acquire(home):
        return [_refusal(org, "IssuerUnavailable", home, issuer, timeout=0.3)]


def _no_id_token(org, issuer, home):
    issuer.state.id_token = IdTokenShape(include=False)
    return [_refusal(org, "IssuerUnavailable", home, issuer)]


def _bad_signature(org, issuer, home):
    issuer.state.id_token = IdTokenShape(sign_with="other")
    return [_refusal(org, "ProofInvalid", home, issuer)]


def _unknown_kid(org, issuer, home):
    issuer.state.id_token = IdTokenShape(kid=OTHER_KID)
    return [_refusal(org, "ProofInvalid", home, issuer)]


def _token_sub_differs(org, issuer, home):
    issuer.state.id_token = IdTokenShape(sub=OTHER_SUB)
    return [_refusal(org, "PrincipalMismatch", home, issuer)]


def _other_uid(org, issuer, home):
    return [_refusal(org, "PrincipalMismatch", home, issuer, uid=OTHER_UID)]


def _credential_of_other_issuer(org, issuer, home):
    target = seed_home(home.parent / "other-issuer", "http://127.0.0.1:9")
    return [_refusal(org, "PrincipalMismatch", target, issuer)]


_FAILURES = {
    "no-credential": _no_credential,
    "unreadable-credential": _unreadable_credential,
    "refused": _refused,
    "lost-answer": _lost_answer,
    "server-error": _server_error,
    "discovery-down": _discovery_down,
    "unreachable": _unreachable,
    "lock-busy": _lock_busy,
    "no-id-token": _no_id_token,
    "bad-signature": _bad_signature,
    "unknown-kid": _unknown_kid,
    "token-sub-differs": _token_sub_differs,
    "other-uid": _other_uid,
    "credential-of-other-issuer": _credential_of_other_issuer,
}


@pytest.mark.parametrize("case", sorted(_FAILURES))
def test_failures_carry_no_secret(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    org = org_errors()
    caplog.set_level(logging.DEBUG)
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        errors = _FAILURES[case](org, issuer, home)
        assert errors
        forbidden = issuer.secrets() + list(BODY_MARKERS)
        for error in errors:
            texts = [str(error), repr(error), str(getattr(error, "detail", "")), repr(error.args)]
            for secret in forbidden:
                for text in texts:
                    assert secret not in text
        for secret in forbidden:
            assert secret not in caplog.text




def test_successful_mint_logs_no_secret(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        proof = mint(home, issuer=issuer.issuer, keys=issuer.keys())
        proof.write_to(io.BytesIO())
        assert issuer.issued_id_tokens
        for secret in issuer.secrets():
            assert secret not in caplog.text


def test_credential_port_offers_mint_and_not_refresh() -> None:
    from mobe.identity import IdentityCredentialPort, IdentityCredentialService

    assert callable(getattr(IdentityCredentialPort, "mint_org_join_proof", None))
    assert callable(getattr(IdentityCredentialService, "mint_org_join_proof", None))
    assert not hasattr(IdentityCredentialPort, "refresh_access_token")


@pytest.mark.parametrize("logout", [False, True], ids=["same-account-relogin", "logout"])
def test_proof_cannot_be_handed_off_after_login_changes(tmp_path: Path, logout: bool) -> None:
    from mobe.identity import IdentityCredential, write_identity_credential

    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer, generation=3)
        proof = mint(home, issuer=issuer.issuer, keys=issuer.keys())
        path = home / "secrets" / "login.json"
        if logout:
            path.unlink()
        else:
            write_identity_credential(
                IdentityCredential(1, issuer.issuer, "fixture-relogin", "2026-12-01T00:00:00+00:00", 4), path
            )
        sink = io.BytesIO()
        with pytest.raises(org.NotLoggedIn if logout else org.PrincipalMismatch):
            proof.write_to(sink)
        assert sink.getvalue() == b""
        with pytest.raises(org.ProofConsumed):
            proof.write_to(sink)
