"""Every key family of the wire contract works on both transports.

Decision record (file header; no inline comments by repository rule):
- The Rust transport admits a key only if it lies in a family that
  contract/transport-wire/families.json gives to the operation. This file
  reads that contract and, for each family, operation and pattern, builds a
  concrete key that matches the pattern and performs the real operation on a
  real session. The test follows the contract file, so a family added there
  is covered without editing this file.
- A declaring operation proves its key by returning a registration; a
  requesting operation proves it by returning without raising, whether or not
  anything answers. TransportKeyRejected is the failure this file exists to
  catch: it would mean the allow-list refuses a key the product may use.
- The eight key shapes the Python transport accepts and the Rust transport
  rejects are outside these families and are covered in test_query.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest

CONTRACT = Path(__file__).resolve().parents[5] / "contract" / "transport-wire" / "families.json"
DECLARING = {
    "subscribe": lambda s, key: s.subscribe(key, lambda sample: None),
    "observe_liveliness": lambda s, key: s.observe_liveliness(key, lambda sample: None),
    "declare_queryable": lambda s, key: s.declare_queryable(key, lambda selector: None),
    "declare_query_handler": lambda s, key: s.declare_query_handler(key, lambda selector, payload: []),
    "declare_liveliness": lambda s, key: s.declare_liveliness(key),
}
REQUESTING = {
    "put": lambda s, key: s.put(key, b""),
    "get": lambda s, key: s.get(key, timeout=0.3),
    "query": lambda s, key: s.query(key, b"", timeout=0.3),
    "get_liveliness": lambda s, key: s.get_liveliness(key, timeout=0.3),
}


def _contract() -> dict:
    import json

    return json.loads(CONTRACT.read_text())


def _concrete(pattern: str, index: int) -> str:
    """A key that matches ``pattern``: each ``*`` is one segment, ``**`` is two."""

    segments = []
    for segment in pattern.split("/"):
        if segment == "**":
            segments.extend([f"s{index}a", f"s{index}b"])
        elif segment == "*":
            segments.append(f"s{index}")
        else:
            segments.append(segment)
    return "/".join(segments)


def _cases() -> list[tuple[str, str, str, str]]:
    cases = []
    for family in _contract()["families"]:
        for operation, patterns in sorted(family["operations"].items()):
            for index, pattern in enumerate(patterns):
                cases.append((family["name"], operation, pattern, _concrete(pattern, index)))
    return cases


def _assert_key_is_a_member_of_its_family(pattern: str, key: str) -> None:
    pattern_segments, key_segments = pattern.split("/"), key.split("/")
    position = 0
    for segment in pattern_segments:
        if segment == "**":
            return
        assert position < len(key_segments), (pattern, key)
        assert segment in ("*", key_segments[position]), (pattern, key)
        position += 1
    assert position == len(key_segments), (pattern, key)


@pytest.mark.parametrize(
    "family, operation, pattern, key",
    _cases(),
    ids=[f"{family}-{operation}-{index}" for index, (family, operation, _, _) in enumerate(_cases())],
)
def test_every_key_family_of_the_contract_is_accepted(listener, family: str, operation: str, pattern: str, key: str) -> None:
    _assert_key_is_a_member_of_its_family(pattern, key)

    if operation in DECLARING:
        registration = DECLARING[operation](listener, key)
        try:
            assert hasattr(registration, "close"), f"{family}: {operation} returned no registration"
        finally:
            registration.close()
        return
    assert operation in REQUESTING, f"{family}: the contract names an operation this suite does not know: {operation}"
    REQUESTING[operation](listener, key)
