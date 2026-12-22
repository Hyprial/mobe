"""Generate Tailcat's invalid command corpus or verify its exact bytes.

Legacy version refusals keep their original versions. The duplicate tailnetId
example uses raw JSON because a dictionary would collapse the two fields.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from collections.abc import Iterator
from itertools import zip_longest
from pathlib import Path
from typing import Any

CURRENT_VERSION = 8

ZERO_KEY = f"nodekey:{'0' * 64}"
SAMPLE_HEX = "0123456789abcdef" * 4
SAMPLE_KEY = f"nodekey:{SAMPLE_HEX}"
ALT_KEY = f"nodekey:{'fedcba9876543210' * 4}"
SAMPLE_DEVICE_UID = "0123456789abcdef" * 2
SAMPLE_SIGNING_KEY = base64.b64encode(b"\x02" * 32).decode("ascii")
EXPIRES_AT_MS = 1793076000000

TARGET_REL = Path("contract") / "sidecar-tailcat" / "golden" / "invalid-commands.jsonl"
TARGET = Path(__file__).resolve().parents[2] / TARGET_REL

INVALID_UP_TARGETS = (
    "127.0.0.1:7443",
    "tcp:0.0.0.0:7443",
    "tcp:192.168.1.2:7443",
    "tcp:127.0.0.2:7443",
    "tcp:[::1]:7443",
    "tcp:localhost:7443",
    "tcp:127.0.0.1:0",
    "tcp:127.0.0.1:70000",
    "tcp/127.0.0.1:7443",
    "unix:relative",
)


def command(op: str, /, *, version: int = CURRENT_VERSION, **fields: Any) -> str:
    return json.dumps({"v": version, "op": op, **fields}, separators=(",", ":"), ensure_ascii=True)


def up_command(
    inbound_target: str = "unix:/tmp/private/zenoh.sock", *, request_id: str | None = "up", **extra: Any
) -> str:
    fields: dict[str, Any] = {"requestId": request_id} if request_id is not None else {}
    fields.update(
        keyFile="/tmp/key",
        addressFile="/tmp/address",
        membershipStore="/tmp/membership.json",
        owner="alice",
        deviceId="a",
        inboundTarget=inbound_target,
        **extra,
    )
    return command("up", **fields)


def expose_command(
    *,
    request_id: str | None = "r",
    port: int = 8448,
    target: str = "tcp:127.0.0.1:8081",
    proxy_protocol: str = "",
    **extra: Any,
) -> str:
    fields: dict[str, Any] = {"requestId": request_id} if request_id is not None else {}
    fields.update(port=port, target=target, proxyProtocol=proxy_protocol, **extra)
    return command("expose", **fields)


def iter_lines() -> Iterator[str]:
    yield command("status", version=5)
    yield command("status", version=6)
    yield command("allow", requestId="allow", keys=[], allowAny=False)

    yield up_command(allow=[])
    for target in INVALID_UP_TARGETS:
        yield up_command(target)
    yield up_command(peerPort=7447, controlPort=7447)
    yield up_command(request_id=None)

    yield expose_command(
        request_id=None, port=8449, target="unix:/tmp/private/backend", proxy_protocol="v2", admission="any"
    )
    yield command("mobile-expose", requestId="r", port=7449, target="tcp:127.0.0.1:8080")
    yield command("mobile-expose", port=7449, target="unix:/run/mobe/app.sock")
    yield command("mobile-expose", requestId="r", port=80, target="unix:/run/mobe/app.sock")
    yield command("mobile-unexpose", port=7449)

    yield expose_command(admission="keys")
    yield expose_command(admission="keys", keys=None)
    yield expose_command(admission="allow", keys=[])
    yield expose_command(keys=[])
    yield expose_command(admission="keys", keys=["not-a-nodekey"])
    yield expose_command(admission="keys", keys=[ZERO_KEY])
    yield expose_command(port=8447, target="tcp:127.0.0.1:8080")
    yield expose_command(admission="keys", keys=[SAMPLE_KEY, SAMPLE_KEY])
    yield expose_command(admission="keys", keys=[f"nodekey:{SAMPLE_HEX.upper()}"])
    yield expose_command(admission="keys", keys=[SAMPLE_HEX])

    yield command("roster-fetch", params={"tailnetId": "org-space"})
    yield command("roster-fetch", requestId="r", params={"tailnetId": "org-space", "extra": 1})
    yield f'{{"v":{CURRENT_VERSION},"op":"roster-fetch","requestId":"r","params":{{"tailnetId":"one","tailnetId":"two"}}}}'
    yield command("roster-fetch", requestId="r", params={"tailnetId": "org-space"}, sender=None)
    revoke = {"operationId": "op", "tailnetId": "org-space", "deviceIds": ["b"]}
    yield command(
        "member-revoke",
        requestId="r",
        params={**revoke, "expectedRevision": 2**53, "confirmed": True, "reason": "test"},
    )
    yield command(
        "member-revoke",
        requestId="r",
        params={**revoke, "expectedRevision": 1, "reason": "missing confirmation"},
    )
    yield command("membership-status", requestId="r", params=None)
    commands = TARGET.with_name("commands.jsonl").read_text(encoding="utf-8").splitlines()
    roster = next(
        row
        for row in map(json.loads, commands)
        if row["op"] == "dm-roster" and row.get("requestId") == "roster"
    )
    del roster["params"]["spaceId"]
    yield json.dumps(roster, separators=(",", ":"))

    yield command("status", extra=1)
    yield command("map-peer", peer="a", address="tcPlaceholder")
    yield command("map-peer", peer="a", address="tcPlaceholder", slot="relative")
    yield command("map-peer", peer="a", address="tcPlaceholder", slot="tcp:0.0.0.0:0")
    yield command("map-service", requestId="r", name="api")
    yield command("derive-client-key", serverPublic="nodekey:a")
    yield command("unknown")

    for target in ("tcp:127.0.0.1:8080", "tcp:[::1]:8080"):
        yield expose_command(
            request_id=None, port=8449, target=target, proxy_protocol="v2", admission="allow"
        )

    invite = {"operationId": "invite-1", "tailnetId": "org-space"}
    yield command(
        "invite-create",
        requestId="invite-v2",
        params={**invite, "owner": "bob", "expiresAtMs": EXPIRES_AT_MS},
    )
    yield command(
        "invite-create", requestId="invite-no-space", params={**invite, "expiresAtMs": EXPIRES_AT_MS}
    )
    yield command(
        "invite-create",
        requestId="invite-half-bound",
        params={
            **invite,
            "spaceId": "org-space",
            "expiresAtMs": EXPIRES_AT_MS,
            "boundOwner": "bob",
            "boundClientPublic": SAMPLE_KEY,
        },
    )
    yield command(
        "invite-create",
        requestId="invite-prefixed-uid",
        params={
            **invite,
            "spaceId": "org-space",
            "expiresAtMs": EXPIRES_AT_MS,
            "boundOwner": "bob",
            "boundSubject": "user:sub-1",
            "boundClientPublic": SAMPLE_KEY,
        },
    )

    binding = {"requestId": "req-1", "mailboxId": "mb-1", "org": "acme", "uid": "sub-oidc-9876"}
    yield command(
        "mailbox-seal",
        requestId="ms-missing-owner",
        binding={**binding, "devicePublicKey": SAMPLE_KEY, "expiresAtMs": EXPIRES_AT_MS},
        payload="placeholder",
    )
    yield command(
        "mailbox-seal",
        requestId="ms-prefixed-uid",
        binding={
            **binding,
            "uid": "user:sub-1",
            "owner": "bob",
            "devicePublicKey": SAMPLE_KEY,
            "expiresAtMs": EXPIRES_AT_MS,
        },
        payload="placeholder",
    )
    yield command(
        "mailbox-open",
        requestId="mo-bad-auth",
        authorityServerPublic="not-a-key",
        binding=binding,
        ciphertext="QUJD",
    )
    yield command(
        "mailbox-open",
        requestId="mo-padded",
        authorityServerPublic=ALT_KEY,
        binding=binding,
        ciphertext="QUJD=",
    )
    yield command("down", version=7)
    yield command("org-member-admitted", requestId="admit-1", code="")
    yield command(
        "invite-withdraw",
        requestId="withdraw",
        params={"tailnetId": "org-space", "operationId": "op", "inviteId": "invite-1"},
    )
    yield command(
        "invite-decisions", requestId="list", params={"tailnetId": "org-space", "token": "invalid"}
    )

    yield command(
        "invite-create", requestId="invite-existing-unbound",
        params={
            "operationId": "invite-existing-invalid-1",
            "tailnetId": "org-space",
            "spaceId": "child-space",
            "expiresAtMs": EXPIRES_AT_MS,
            "existingMember": True,
        },
    )

    signing = {"deviceUid": SAMPLE_DEVICE_UID, "publicKey": SAMPLE_SIGNING_KEY}
    for params in (
        {**signing, "deviceUid": SAMPLE_DEVICE_UID.upper()},
        {**signing, "publicKey": SAMPLE_SIGNING_KEY.rstrip("=")},
        {**signing, "tailnetId": "root"},
    ):
        yield command("signing-key-set", requestId="k1", params=params)
    yield command("member-signing-key", requestId="k1", params={"tailnetId": "root", **signing})
    yield command(
        "dm-roster", requestId="k1", params={"tailnetId": "root", "spaceId": "root", "signingKeys": False}
    )


def render_bytes() -> bytes:
    return ("\n".join(iter_lines()) + "\n").encode("utf-8")


def first_diff_line(actual: bytes, expected: bytes) -> int:
    pairs = zip_longest(actual.splitlines(keepends=True), expected.splitlines(keepends=True))
    return next((i for i, (left, right) in enumerate(pairs, 1) if left != right), 1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate or verify invalid-commands.jsonl.")
    parser.add_argument("--write", action="store_true", help="write the fixed repo-relative golden file")
    args = parser.parse_args(argv)
    expected = render_bytes()
    if args.write:
        TARGET.parent.mkdir(parents=True, exist_ok=True)
        TARGET.write_bytes(expected)
        print(f"wrote {TARGET_REL.as_posix()} ({len(expected)} bytes)")
        return 0
    try:
        actual = TARGET.read_bytes()
    except FileNotFoundError:
        print(f"FAIL missing {TARGET_REL.as_posix()}; run with --write", file=sys.stderr)
        return 1
    if actual != expected:
        line_no = first_diff_line(actual, expected)
        print(
            f"FAIL {TARGET_REL.as_posix()} differs at line {line_no} "
            f"(actual {len(actual)} bytes, expected {len(expected)} bytes); run with --write",
            file=sys.stderr,
        )
        return 1
    print(f"PASS {TARGET_REL.as_posix()} ({len(expected)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
