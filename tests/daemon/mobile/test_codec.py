'''Wire-spec test vectors and negative controls for mobile pairing codecs.'''

from __future__ import annotations

import hashlib
import json
import re

import pytest

from mobe.core.edge.api.request_catalog.mobile import (
    DEFAULT_MOBILE_PORT, INTRO_KIND, PAIRING_KIND, canonical_json_bytes, derive_target_host,
    encode_intro_code, encode_pairing_code, generate_bearer, generate_pairing_secret,
    generate_short_code, normalize_short_code, parse_intro_code, parse_pairing_code,
    sha256_hex, short_code_to_secret,
)
from mobe.core.edge.api.request_catalog.mobile.codec import encode_pairing_link, parse_pairing_link, validate_installation_name

from .support import VECTOR_ADDRESS as ADDR, VECTOR_OWNER_UID as UID, VECTOR_SERVER_PUBLIC as PUB, VECTOR_TARGET_HOST as HOST

QR, SHORT, EXP = 'A' * 43, 'code:48213057', 1_794_412_800_000


def _h(raw: str) -> tuple[int, str]:
    b = raw.encode('utf-8')
    return len(b), hashlib.sha256(b).hexdigest()


def test_target_host_derivation_vector_matches_spec_7_2() -> None:
    d = derive_target_host(UID, PUB)
    assert d == HOST and derive_target_host('u:other', PUB) != d and derive_target_host(UID, 'nodekey:' + ('0' * 63) + '2') != d


def test_canonical_json_and_hash_vectors_match_spec_7_1_and_7_3() -> None:
    assert DEFAULT_MOBILE_PORT == 7449
    assert _h(encode_intro_code(target_host=HOST, address=ADDR, server_public=PUB, port=7448)) == (211, 'a34f56daf35b18b5fe99d0599f08b7242bd6587e3f8fb2a96bb0665c8385f149')
    assert _h(encode_pairing_code(target_host=HOST, secret=QR, expires_at_ms=EXP)) == (163, '6e622b471b6042743b395d1c156935828a7e8acdb7149147faca39a977ae7a25')
    assert _h(encode_pairing_code(target_host=HOST, secret=SHORT, expires_at_ms=EXP)) == (133, '3b6cc5203a05018e6accce3c6ee9f53c573c2ce0723775f8e04e61b9fdaaddee')
    assert sha256_hex(QR) == '0f007385b6f9d4b7eeb2748605afe1a984a0a3bfa3f014d09e2a784ce9e5cd1a'
    assert sha256_hex(SHORT) == '0575d902b26b88a6074b0575666ef222e36245ebc20072b98de3f80ea01217cd'


def test_canonical_json_preserves_unicode_without_ascii_escaping() -> None:
    assert canonical_json_bytes({'b': '手机', 'a': 1}) == '{"a":1,"b":"手机"}'.encode('utf-8')


def test_short_code_generation_and_normalization() -> None:
    for _ in range(32):
        assert re.fullmatch(r'^[1-9][0-9]{7}$', generate_short_code())
        assert re.fullmatch(r'^[A-Za-z0-9_-]{43}$', generate_pairing_secret())
        assert re.fullmatch(r'^[A-Za-z0-9_-]{43}$', generate_bearer())
    assert normalize_short_code('4821-3057') == '48213057' == normalize_short_code(' 4821 3057 ')
    assert short_code_to_secret('4821-3057') == SHORT
    for bad in ('08213057', '4821305', '482130579', '4821abcd', '', 'code:48213057'):
        with pytest.raises(ValueError):
            normalize_short_code(bad)


def test_intro_and_pairing_parse_roundtrip_and_strict_rejections() -> None:
    ir = encode_intro_code(target_host=HOST, address=ADDR, server_public=PUB)
    i = parse_intro_code(ir)
    assert (i.version, i.target_host, i.address, i.server_public, i.port) == (1, HOST, ADDR, PUB, DEFAULT_MOBILE_PORT)
    pr = encode_pairing_code(target_host=HOST, secret=QR, expires_at_ms=EXP)
    p = parse_pairing_code(pr)
    assert (p.version, p.target_host, p.secret, p.expires_at_ms) == (1, HOST, QR, EXP)

    bi = json.loads(ir)
    for bad in (
        {**bi, 'extra': 1}, {k: v for k, v in bi.items() if k != 'port'},
        {**bi, 'v': 2}, {**bi, 'v': True}, {**bi, 'kind': PAIRING_KIND},
        {**bi, 'address': 'not-tailcat'}, {**bi, 'serverPublic': 'nodekey:1234'},
        {**bi, 'port': 80}, {**bi, 'port': True}, {**bi, 'secret': QR},
    ):
        with pytest.raises(ValueError):
            parse_intro_code(json.dumps(bad))

    bp = json.loads(pr)
    for bad in (
        {**bp, 'address': ADDR}, {k: v for k, v in bp.items() if k != 'secret'},
        {**bp, 'v': 2}, {**bp, 'v': True}, {**bp, 'kind': INTRO_KIND},
        {**bp, 'secret': 'too-short'}, {**bp, 'secret': 'code:01234567'},
        {**bp, 'expiresAtMs': '1234'}, {**bp, 'expiresAtMs': True}, {**bp, 'targetHost': 'h.INVALID'},
    ):
        with pytest.raises(ValueError):
            parse_pairing_code(json.dumps(bad))


def test_duplicate_json_keys_and_installation_name_unicode_rules() -> None:
    for fn, raw in (
        (parse_intro_code, f'{{"address":"{ADDR}","kind":"{INTRO_KIND}","port":7448,"port":7449,"serverPublic":"{PUB}","targetHost":"{HOST}","v":1}}'),
        (parse_pairing_code, f'{{"expiresAtMs":1794412800000,"kind":"{PAIRING_KIND}","secret":"{QR}","secret":"{SHORT}","targetHost":"{HOST}","v":1}}'),
    ):
        with pytest.raises(ValueError, match='duplicate'):
            fn(raw)
    assert validate_installation_name('  👩\u200d💻 Alice Phone  ') == '👩\u200d💻 Alice Phone'
    assert validate_installation_name('Family 👨\u200d👩\u200d👧') == 'Family 👨\u200d👩\u200d👧'
    for bad in ('', '   ', 'a\x00b', 'a\nb', 'a\x7fb', 'a\x85b', 'a\ud800b'):
        with pytest.raises(ValueError):
            validate_installation_name(bad)


def test_pairing_link_carries_intro_and_pairing_codes_and_rejects_foreign_input() -> None:
    link = encode_pairing_link(target_host=HOST, address=ADDR, server_public=PUB, port=7448, secret=QR, expires_at_ms=EXP)
    assert link.startswith('mobe://pair?v=1&') and len(link) < 260
    intro, pairing = parse_pairing_link(link)
    assert (intro.target_host, intro.address, intro.server_public, intro.port) == (HOST, ADDR, PUB, 7448)
    assert (pairing.target_host, pairing.secret, pairing.expires_at_ms) == (HOST, QR, EXP)
    with pytest.raises(ValueError):
        encode_pairing_link(target_host=HOST, address=ADDR, server_public=PUB, port=7448, secret=SHORT, expires_at_ms=EXP)
    for bad in (
        'https://example.invalid/pair', 'mobe://pair?v=2' + link[len('mobe://pair?v=1'):],
        link.replace('&p=7448', ''), link + '&x=1', link + '&p=7448', link.replace('&p=7448', '&p=80'),
        link.replace(f'&s={QR}', '&s=short'),
    ):
        with pytest.raises(ValueError):
            parse_pairing_link(bad)
