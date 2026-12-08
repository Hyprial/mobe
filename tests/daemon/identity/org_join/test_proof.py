"""Verification rules of the org-join proof port (rule table rows 1-46).

Decisions recorded here instead of inline:

* Every rejection is one ``pytest.param`` in ``REJECTIONS`` so the exception
  type/code assertion and the no-token-fragment assertion (row 28) cover the
  same set.  Segments shorter than 12 characters are not leak-checked: a
  1-character prefix would trivially occur inside any message.
* Segment-encoding mutations (row 15) are re-signed over the mutated text, so
  the only thing wrong with such a token is its encoding.  An unmutated
  re-sign is the positive control.
* Row 46 cannot be isolated from decode failure: a multi-byte token is never
  valid base64url, so the case only proves it is refused.
* The key source is an explicit ``keys`` argument (port v2.2, architecture
  rule A7): there is no module state to install, restore or leak between tests.
"""

from __future__ import annotations

import json
import math

import pytest
from .support import (
    CLIENT_ID,
    ISSUER,
    NOW,
    b64url,
    default_claims,
    default_header,
    make_token,
    sign_rs256,
)

from mobe.core.app.identity.jwks import JwksUnavailable, issuer_keys_source
from mobe.core.domain.cells.kinds.org.interface import (
    IAT_CLOCK_SKEW_S,
    IAT_MAX_AGE_S,
    MAX_TOKEN_BYTES,
    IssuerUnavailable,
    NotLoggedIn,
    OrgJoinProofError,
    PrincipalMismatch,
    ProofConsumed,
    ProofExpired,
    ProofInvalid,
    VerifiedPrincipal,
    verify_org_join_proof,
)
from mobe.core.domain.cells.kinds.org.network.join.proof.proof import verify_org_join_id_token

SUB = default_claims()["sub"]
FEISHU_SUB = "ou_" + "a1b2c3d4" * 4
ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


def claims(**over) -> dict:
    value = default_claims()
    value.update(over)
    return value


def claims_without(*names) -> dict:
    value = default_claims()
    for name in names:
        value.pop(name)
    return value


def header(**over) -> dict:
    value = default_header()
    value.update(over)
    return value


def verify(token, keys, **kw):
    kw.setdefault("issuer", ISSUER)
    kw.setdefault("now", NOW)
    return verify_org_join_id_token(token, keys=keys, **kw)


def split(token):
    return token.split(".")


def resign(header_segment, claims_segment, key="primary"):
    from .support import _generate_keys

    signing_input = (header_segment + "." + claims_segment).encode("ascii")
    return signing_input.decode("ascii") + "." + b64url(
        sign_rs256(_generate_keys()[key], signing_input)
    )


def public_keys():
    from .support import _generate_keys

    keys = _generate_keys()
    return {keys["kid"][name]: keys[name].public_key() for name in ("primary", "other", "small")}


def with_kid(kid):
    from .support import _generate_keys

    keys = public_keys()
    keys[kid] = _generate_keys()["primary"].public_key()
    return keys


def rej(case_id, token, exc, **kw):
    return pytest.param(token, kw, exc, id=case_id)


def good():
    return make_token()


def _search_segment(index, predicate):
    for i in range(400):
        if index == 0:
            kid = f"k>?{i}>>"
            token = make_token(header=header(kid=kid))
            override = with_kid(kid)
        else:
            token = make_token(claims=claims(preferred_username="u" + "?>" * (i % 5) + str(i)))
            override = None
        if predicate(split(token)[index]):
            return token, override
    raise AssertionError("no segment variant found")


def _non_shortest(segment):
    flipped = ALPHABET[ALPHABET.index(segment[-1]) | 1]
    return segment[:-1] + flipped


def _encoding_mutations():
    cases = []
    for index, name in enumerate(("header", "claims", "signature")):
        for label, predicate, mutate in (
            ("non-shortest", lambda s: len(s) % 4 in (2, 3), _non_shortest),
            ("standard-alphabet", lambda s: "-" in s or "_" in s,
             lambda s: s.replace("-", "+").replace("_", "/")),
            ("padded", lambda s: True, lambda s: s + "="),
        ):
            token, override = _search_segment(index, predicate)
            parts = split(token)
            parts[index] = mutate(parts[index])
            mutated = ".".join(parts) if index == 2 else resign(parts[0], parts[1])
            cases.append((f"{name}-{label}", mutated, override))
    return cases


def sized_token(target):
    for pad in range(8):
        kid = "k" * (1 + pad)
        lo, hi = 0, target
        while lo < hi:
            mid = (lo + hi) // 2
            size = len(
                make_token(header=header(kid=kid), claims=claims(padding="x" * mid)).encode()
            )
            if size < target:
                lo = mid + 1
            else:
                hi = mid
        token = make_token(header=header(kid=kid), claims=claims(padding="x" * lo))
        if len(token.encode()) == target:
            return token, with_kid(kid)
    raise AssertionError("no token of the requested size")


def _numeric(name):
    return [
        ("string", "1800000000"),
        ("null", None),
        ("true", True),
        ("false", False),
        ("negative", -1),
        ("two-pow-53", 2**53),
        ("float-nan", float("nan")),
        ("float-inf", float("inf")),
        ("float-neg-inf", float("-inf")),
        ("list", [1]),
        ("object", {"v": 1}),
    ]


def _build_rejections():
    out = []
    h, c, s = split(good())

    out.append(rej("wrong-signature", make_token(key="other"), ProofInvalid))
    out.append(rej("tampered-claims", resign(h, b64url(b'{"iss":"x"}'), key="other"), ProofInvalid))
    out.append(rej("exp-equal-now", make_token(claims=claims(exp=NOW)), ProofExpired))
    out.append(rej("exp-past", make_token(claims=claims(exp=NOW - 1)), ProofExpired))
    out.append(rej("iat-too-old", make_token(claims=claims(iat=NOW - IAT_MAX_AGE_S - 1)), ProofExpired))
    out.append(rej("iat-too-new", make_token(claims=claims(iat=NOW + IAT_CLOCK_SKEW_S + 1)), ProofExpired))
    out.append(rej("nbf-future", make_token(claims=claims(nbf=NOW + 1)), ProofExpired))
    out.append(rej("aud-other", make_token(claims=claims(aud="other-client")), ProofInvalid))
    out.append(rej("aud-array-mixed", make_token(claims=claims(aud=[CLIENT_ID, "other-client"])), ProofInvalid))
    out.append(rej("aud-array-single", make_token(claims=claims(aud=[CLIENT_ID])), ProofInvalid))
    out.append(rej("aud-missing", make_token(claims=claims_without("aud")), ProofInvalid))
    out.append(rej("iss-other", make_token(claims=claims(iss="https://other.example.test")), ProofInvalid))
    out.append(rej("iss-trailing-slash", make_token(claims=claims(iss=ISSUER + "/")), ProofInvalid))
    out.append(rej("iss-missing", make_token(claims=claims_without("iss")), ProofInvalid))
    out.append(rej("issuer-arg-trailing-slash", good(), ProofInvalid, issuer=ISSUER + "/"))
    out.append(rej("sub-unsupported", make_token(claims=claims(sub="unsupported-subject")), ProofInvalid))
    out.append(rej("sub-missing", make_token(claims=claims_without("sub")), ProofInvalid))
    out.append(rej("sub-number", make_token(claims=claims(sub=123)), ProofInvalid))
    for typ in ("at+jwt", "JWE", "jwt", "", None):
        out.append(rej(f"typ-{typ!r}", make_token(header=header(typ=typ)), ProofInvalid))
    for alg in ("none", "HS256", "RS512", "rs256", None):
        out.append(rej(f"alg-{alg!r}", make_token(header=header(alg=alg)), ProofInvalid))
    out.append(rej("alg-missing", make_token(header={"kid": "kid-primary"}), ProofInvalid))
    out.append(rej(
        "dup-header-field",
        make_token(header_json=b'{"alg":"RS256","kid":"kid-primary","kid":"kid-primary"}'),
        ProofInvalid,
    ))
    dup_alg = b'{"alg":"RS256","alg":"RS256","kid":"kid-primary"}'
    out.append(rej("dup-header-alg", make_token(header_json=dup_alg), ProofInvalid))
    body = json.dumps(default_claims(), separators=(",", ":")).encode()
    out.append(rej("dup-claims-same-value", make_token(claims_json=body[:-1] + b',"sub":"' + SUB.encode() + b'"}'), ProofInvalid))
    out.append(rej("dup-claims-other-value", make_token(claims_json=body[:-1] + b',"sub":"other"}'), ProofInvalid))
    for name, token, override in _encoding_mutations():
        kw = {"_keys": override} if override else {}
        out.append(rej(f"b64-{name}", token, ProofInvalid, **kw))
    out.append(rej("segments-two", f"{h}.{c}", ProofInvalid))
    out.append(rej("segments-one", h, ProofInvalid))
    out.append(rej("segments-zero", "", ProofInvalid))
    out.append(rej("segments-four", f"{h}.{c}.{s}.x", ProofInvalid))
    out.append(rej("segments-five", f"{h}.{c}.{s}.x.y", ProofInvalid))
    out.append(rej("segments-dots-only", "..", ProofInvalid))
    out.append(rej("segment-empty-middle", f"{h}..{s}", ProofInvalid))
    out.append(rej("segment-empty-first", f".{c}.{s}", ProofInvalid))
    out.append(rej("segment-empty-last", f"{h}.{c}.", ProofInvalid))
    big, big_keys = sized_token(MAX_TOKEN_BYTES + 1)
    out.append(rej("size-65537", big, ProofInvalid, _keys=big_keys))
    out.append(rej("size-multibyte", "€" * 21846, ProofInvalid))
    out.append(rej("kid-unknown", make_token(header=header(kid="kid-unknown")), ProofInvalid))
    out.append(rej("rsa-too-small", make_token(header=header(kid="kid-small"), key="small"), ProofInvalid))
    out.append(rej("expected-uid-mismatch", good(), PrincipalMismatch, expected_uid="u.someone-else"))
    for label, value in _numeric("exp"):
        out.append(rej(f"exp-{label}", make_token(claims=claims(exp=value)), ProofInvalid))
        out.append(rej(f"iat-{label}", make_token(claims=claims(iat=value)), ProofInvalid))
    out.append(rej("exp-missing", make_token(claims=claims_without("exp")), ProofInvalid))
    out.append(rej("iat-missing", make_token(claims=claims_without("iat")), ProofInvalid))
    for extra in ("jwk", "x5u", "crit", "jku", "x5c"):
        out.append(rej(f"header-extra-{extra}", make_token(header=header(**{extra: "v"})), ProofInvalid))
    for label, kid in (
        ("number", 7),
        ("null", None),
        ("array", ["kid-primary"]),
        ("empty", ""),
        ("1025-bytes", "k" * 1025),
        ("two-byte-chars-1026-bytes", "é" * 513),
    ):
        out.append(rej(f"kid-{label}", make_token(header=header(kid=kid)), ProofInvalid))
    for label, raw in (
        ("array", b"[]"),
        ("number", b"1"),
        ("string", b'"x"'),
        ("null", b"null"),
        ("invalid-utf8", b"\xff\xfe\xfd"),
        ("invalid-json", b"{not json"),
    ):
        out.append(rej(f"claims-{label}", make_token(claims_json=raw), ProofInvalid))
        out.append(rej(f"header-{label}", make_token(header_json=raw), ProofInvalid))
    for label, token in (("none", None), ("int", 7), ("bytes", good().encode()), ("list", [good()])):
        out.append(rej(f"token-type-{label}", token, ProofInvalid))
    for label, now in (
        ("nan", float("nan")),
        ("inf", float("inf")),
        ("neg-inf", float("-inf")),
        ("string", "1800000000"),
        ("none", None),
    ):
        out.append(rej(f"now-{label}", good(), ProofInvalid, now=now))
    return out


REJECTIONS = _build_rejections()


def run_rejection(token, kw):
    kw = dict(kw)
    keys = kw.pop("_keys", None) or public_keys()
    return verify(token, keys, **kw)


@pytest.mark.parametrize(("token", "kw", "exc"), REJECTIONS)
def test_rejection_type_and_code(token, kw, exc):
    with pytest.raises(OrgJoinProofError) as caught:
        run_rejection(token, kw)
    assert type(caught.value) is exc
    assert caught.value.code == exc.code


@pytest.mark.parametrize(("token", "kw", "exc"), REJECTIONS)
def test_rejection_message_never_carries_token_fragments(token, kw, exc):
    with pytest.raises(OrgJoinProofError) as caught:
        run_rejection(token, kw)
    shown = (str(caught.value), repr(caught.value), str(caught.value.detail))
    if isinstance(token, str):
        for segment in token.split("."):
            if len(segment) >= 12:
                for text in shown:
                    assert segment[:12] not in text


def test_exception_codes_are_stable():
    assert NotLoggedIn.code == "JOIN_NOT_LOGGED_IN"
    assert PrincipalMismatch.code == "JOIN_IDENTITY_MISMATCH"
    assert ProofExpired.code == "JOIN_PROOF_EXPIRED"
    assert ProofInvalid.code == "JOIN_PROOF_INVALID"
    assert IssuerUnavailable.code == "JOIN_PROOF_UNAVAILABLE"
    assert ProofConsumed.code == "JOIN_PROOF_CONSUMED"
    for exc in (NotLoggedIn, PrincipalMismatch, ProofExpired, ProofInvalid, IssuerUnavailable, ProofConsumed):
        assert issubclass(exc, OrgJoinProofError)


def test_constants():
    assert (IAT_MAX_AGE_S, IAT_CLOCK_SKEW_S, MAX_TOKEN_BYTES) == (300, 60, 65536)


def test_accepts_the_measured_betterauth_shape(keys):
    principal = verify(make_token(), keys)
    assert principal == VerifiedPrincipal(ISSUER, "u." + SUB, None)
    assert principal.generation is None


@pytest.mark.parametrize("sub", [FEISHU_SUB, SUB], ids=["feishu-ou", "uuid"])
def test_accepts_both_subject_shapes_without_rewriting(keys, sub):
    principal = verify(make_token(claims=claims(sub=sub)), keys)
    assert principal.uid == "u." + sub
    assert principal.issuer == ISSUER


@pytest.mark.parametrize("iat", [NOW - IAT_MAX_AGE_S, NOW + IAT_CLOCK_SKEW_S], ids=["oldest", "newest"])
def test_iat_window_bounds_are_inclusive(keys, iat):
    assert verify(make_token(claims=claims(iat=iat)), keys).uid == "u." + SUB


def test_typ_jwt_is_accepted(keys):
    assert verify(make_token(header=header(typ="JWT")), keys).uid == "u." + SUB


@pytest.mark.parametrize("nbf", [NOW, NOW - 1], ids=["equal", "past"])
def test_nbf_not_after_now_is_accepted(keys, nbf):
    assert verify(make_token(claims=claims(nbf=nbf)), keys).uid == "u." + SUB


def test_expected_uid_match_is_accepted(keys):
    assert verify(good(), keys, expected_uid="u." + SUB).uid == "u." + SUB


def test_default_claims_extras_are_ignored(keys):
    extra = claims(azp="not-mobe", sid="s", something_else=[1, 2])
    assert verify(make_token(claims=extra), keys).uid == "u." + SUB


def test_resign_control_is_accepted(keys):
    h, c, _ = split(good())
    assert verify(resign(h, c), keys).uid == "u." + SUB


@pytest.mark.parametrize(
    "kid", ["k", "k" * 1024, "é" * 512], ids=["one-byte", "1024-bytes", "1024-bytes-two-byte-chars"]
)
def test_kid_length_bounds_are_inclusive(kid):
    token = make_token(header=header(kid=kid))
    assert verify(token, with_kid(kid)).uid == "u." + SUB


@pytest.mark.parametrize("target", [MAX_TOKEN_BYTES], ids=["exactly-65536"])
def test_token_of_exactly_the_limit_is_accepted(target):
    token, override = sized_token(target)
    assert len(token.encode("utf-8")) == target
    assert verify(token, override).uid == "u." + SUB


def test_unknown_now_types_do_not_fall_through(keys):
    with pytest.raises(ProofInvalid):
        verify(good(), keys, now=math.nan)


def test_proof_accepts_with_installed_keys(keys_source):
    principal = verify_org_join_proof(good(), NOW, issuer=ISSUER, keys=keys_source)
    assert principal == VerifiedPrincipal(ISSUER, "u." + SUB, None)


def test_proof_rejects_wrong_signature_with_installed_keys(keys_source):
    with pytest.raises(ProofInvalid):
        verify_org_join_proof(make_token(key="other"), NOW, issuer=ISSUER, keys=keys_source)


def test_proof_rejects_expired_with_installed_keys(keys_source):
    with pytest.raises(ProofExpired):
        verify_org_join_proof(make_token(claims=claims(exp=NOW - 1)), NOW, issuer=ISSUER, keys=keys_source)


def test_proof_expected_uid_mismatch(keys_source):
    with pytest.raises(PrincipalMismatch):
        verify_org_join_proof(good(), NOW, issuer=ISSUER, expected_uid="u.other", keys=keys_source)


@pytest.mark.parametrize(
    "error",
    [JwksUnavailable("x"), OSError("x"), ValueError("x"), RuntimeError("x"), KeyError("x")],
    ids=["jwks-unavailable", "os-error", "value-error", "runtime-error", "key-error"],
)
def test_provider_exception_is_issuer_unavailable(error):
    def provider(issuer):
        raise error

    with pytest.raises(IssuerUnavailable) as caught:
        verify_org_join_proof(good(), NOW, issuer=ISSUER, keys=provider)
    assert caught.value.code == "JOIN_PROOF_UNAVAILABLE"


def test_provider_empty_mapping_is_issuer_unavailable():
    with pytest.raises(IssuerUnavailable):
        verify_org_join_proof(good(), NOW, issuer=ISSUER, keys=lambda issuer: {})


def test_missing_key_source_is_refused_before_any_lookup():
    with pytest.raises(TypeError):
        verify_org_join_proof(good(), NOW, issuer=ISSUER)


def test_provider_receives_the_issuer_verbatim(keys):
    seen = []

    def provider(issuer):
        seen.append(issuer)
        return dict(keys)

    slash = ISSUER + "/"
    verify_org_join_proof(make_token(claims=claims(iss=slash)), NOW, issuer=slash, keys=provider)
    assert seen == [slash]


def test_each_call_uses_only_the_source_it_is_given(keys):
    with pytest.raises(IssuerUnavailable):
        verify_org_join_proof(good(), NOW, issuer=ISSUER, keys=lambda issuer: {})
    assert verify_org_join_proof(
        good(), NOW, issuer=ISSUER, keys=lambda issuer: dict(keys)
    ).uid == "u." + SUB


def jwks_documents(issuer):
    from .support import _generate_keys

    numbers = _generate_keys()["primary"].public_key().public_numbers()

    def encode(value):
        return b64url(value.to_bytes((value.bit_length() + 7) // 8, "big"))

    return {
        f"{issuer}/.well-known/openid-configuration": {
            "issuer": issuer,
            "jwks_uri": f"{issuer}/jwks",
        },
        f"{issuer}/jwks": {
            "keys": [
                {
                    "kty": "RSA",
                    "kid": "kid-primary",
                    "alg": "RS256",
                    "use": "sig",
                    "n": encode(numbers.n),
                    "e": encode(numbers.e),
                }
            ]
        },
    }


class RecordingRequest:
    def __init__(self, documents):
        self.documents = documents
        self.calls = []

    def __call__(self, url, *args, **kw):
        self.calls.append(url)
        return self.documents[url]


OTHER_ISSUER = "https://other.example.test"


def test_issuer_source_positive_control_goes_to_the_network_seam():
    request = RecordingRequest(jwks_documents(ISSUER))
    source = issuer_keys_source(request)
    assert verify_org_join_proof(good(), NOW, issuer=ISSUER, keys=source).uid == "u." + SUB
    assert request.calls == [
        f"{ISSUER}/.well-known/openid-configuration",
        f"{ISSUER}/jwks",
    ]


def test_issuer_source_caches_keys_per_issuer():
    request = RecordingRequest(jwks_documents(ISSUER))
    source = issuer_keys_source(request)
    verify_org_join_proof(good(), NOW, issuer=ISSUER, keys=source)
    verify_org_join_proof(good(), NOW, issuer=ISSUER, keys=source)
    assert len(request.calls) == 2


def test_issuer_source_follows_the_issuer_of_each_call():
    request = RecordingRequest({**jwks_documents(ISSUER), **jwks_documents(OTHER_ISSUER)})
    source = issuer_keys_source(request)
    verify_org_join_proof(good(), NOW, issuer=ISSUER, keys=source)
    token = make_token(claims=claims(iss=OTHER_ISSUER))
    assert verify_org_join_proof(token, NOW, issuer=OTHER_ISSUER, keys=source).uid == "u." + SUB
    assert request.calls[2:] == [
        f"{OTHER_ISSUER}/.well-known/openid-configuration",
        f"{OTHER_ISSUER}/jwks",
    ]


@pytest.mark.parametrize(
    "other", [ISSUER + "/", ISSUER.upper()], ids=["trailing-slash", "upper-case"]
)
def test_issuer_source_never_reuses_keys_of_a_near_issuer(other):
    request = RecordingRequest(jwks_documents(ISSUER))
    source = issuer_keys_source(request)
    verify_org_join_proof(good(), NOW, issuer=ISSUER, keys=source)
    token = make_token(claims=claims(iss=other))
    with pytest.raises(IssuerUnavailable):
        verify_org_join_proof(token, NOW, issuer=other, keys=source)
    assert all(not url.startswith(ISSUER + "/.well") for url in request.calls[2:])


def test_issuer_source_request_failure_is_issuer_unavailable():
    def request(url, *args, **kw):
        raise OSError("down")

    with pytest.raises(IssuerUnavailable):
        verify_org_join_proof(good(), NOW, issuer=ISSUER, keys=issuer_keys_source(request))


def test_issuer_source_failure_is_not_cached():
    documents = jwks_documents(ISSUER)
    state = {"down": True}

    def request(url, *args, **kw):
        if state["down"]:
            raise OSError("down")
        return documents[url]

    source = issuer_keys_source(request)
    with pytest.raises(IssuerUnavailable):
        verify_org_join_proof(good(), NOW, issuer=ISSUER, keys=source)
    state["down"] = False
    assert verify_org_join_proof(good(), NOW, issuer=ISSUER, keys=source).uid == "u." + SUB


def test_issuer_source_keeps_a_bounded_number_of_issuers():
    from mobe.core.app.identity.jwks import MAX_CACHED_ISSUERS

    issuers = [f"https://i{n}.example.test" for n in range(MAX_CACHED_ISSUERS + 1)]
    documents = {}
    for issuer in issuers:
        documents.update(jwks_documents(issuer))
    request = RecordingRequest(documents)
    source = issuer_keys_source(request)
    for issuer in issuers:
        source(issuer)
    source(issuers[-1])
    assert len(request.calls) == 2 * len(issuers)
    source(issuers[0])
    assert request.calls[-2:] == [
        f"{issuers[0]}/.well-known/openid-configuration",
        f"{issuers[0]}/jwks",
    ]


@pytest.mark.parametrize(
    "token",
    [
        "a" * (MAX_TOKEN_BYTES + 1),
        "only.two",
        "a..c",
        "@@@.@@@.@@@",
        make_token(header={"alg": "none", "kid": "kid-primary"}),
        make_token(header_json=b'{"alg":"RS256","alg":"RS256","kid":"kid-primary"}'),
        make_token(claims_json=b'{"sub":"x","sub":"y"}'),
    ],
    ids=["too-large", "two-segments", "empty-segment", "bad-alphabet", "alg-none", "dup-header", "dup-claims"],
)
def test_malformed_token_is_refused_before_any_key_lookup(token):
    calls = []

    def lookup(issuer):
        calls.append(issuer)
        raise OSError("issuer down")

    with pytest.raises(ProofInvalid):
        verify_org_join_proof(token, NOW, issuer=ISSUER, keys=lookup)
    assert calls == []


def test_public_face_offers_only_the_injected_verifier():
    from mobe.core.domain.cells.kinds.org import interface
    from mobe.core.domain.cells.kinds.org.network.join import proof as package

    for face in (interface, package):
        assert "verify_org_join_id_token" not in face.__all__
        assert not hasattr(face, "verify_org_join_id_token")
    assert "rsa" not in repr(interface.KeysProvider).lower()
