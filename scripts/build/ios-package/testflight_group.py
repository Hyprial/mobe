#!/usr/bin/env python3
# Decisions (P1, owner via coordinator 2026-12-20):
# - After testflight.yml uploads a build, this waits until App Store Connect
#   has processed it, requires usesNonExemptEncryption to be false (the build
#   must not stop at "Missing Compliance": the bundle declares
#   ITSAppUsesNonExemptEncryption false, decision d-ios-export-compliance), and
#   makes the build reach the internal tester group. An internal group with
#   hasAccessToAllBuilds receives every build by itself; any other internal
#   group gets the build added through its builds relationship. The group is
#   named by the optional IOS_TESTFLIGHT_GROUP variable; without it the app
#   must have exactly one internal group, and that one is used.
# - Standard library only. The ES256 token is signed by openssl (present on
#   the hosted macOS runner) and its DER signature converted to the JOSE r||s
#   form, so the upload job installs no package while it holds the key.
# - The API key path, Key ID and Issuer ID come from the environment, never
#   from argv; nothing secret is printed. Requests go through one injectable
#   function so tests run without the network.
"""Wait for an uploaded TestFlight build, check its export compliance and give it to the internal group."""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

API = "https://api.appstoreconnect.apple.com"
Request = Callable[[str, str, dict | None], tuple[int, dict]]


class TestFlightError(RuntimeError):
    """The build cannot be handed to the tester group."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def der_to_jose(signature: bytes) -> bytes:
    """Convert a DER ECDSA P-256 signature into the 64-byte r||s form JWS uses."""

    if len(signature) < 8 or signature[0] != 0x30:
        raise TestFlightError("openssl returned no DER ECDSA signature")
    index = 2 if signature[1] < 0x80 else 2 + (signature[1] & 0x7F)
    parts = []
    for _ in range(2):
        if signature[index] != 0x02:
            raise TestFlightError("malformed DER ECDSA signature")
        length = signature[index + 1]
        value = signature[index + 2:index + 2 + length].lstrip(b"\x00")
        if len(value) > 32:
            raise TestFlightError("ECDSA signature component longer than 32 bytes")
        parts.append(value.rjust(32, b"\x00"))
        index += 2 + length
    return parts[0] + parts[1]


def token(key_path: str, key_id: str, issuer_id: str, now: int) -> str:
    """Return an App Store Connect API token valid for 20 minutes."""

    header = _b64(json.dumps({"alg": "ES256", "kid": key_id, "typ": "JWT"}, separators=(",", ":")).encode())
    claims = _b64(json.dumps({"iss": issuer_id, "iat": now, "exp": now + 1200, "aud": "appstoreconnect-v1"}, separators=(",", ":")).encode())
    signing_input = f"{header}.{claims}".encode()
    result = subprocess.run(["openssl", "dgst", "-sha256", "-sign", key_path], input=signing_input, capture_output=True, check=False)
    if result.returncode != 0:
        raise TestFlightError("openssl could not sign the App Store Connect token")
    return f"{header}.{claims}.{_b64(der_to_jose(result.stdout))}"


def http_request(bearer: Callable[[], str]) -> Request:
    def request(method: str, path: str, body: dict | None) -> tuple[int, dict]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(API + path, data=data, method=method,
                                     headers={"Authorization": f"Bearer {bearer()}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                text = response.read()
                return response.status, json.loads(text) if text else {}
        except urllib.error.HTTPError as error:
            text = error.read()
            try:
                return error.code, json.loads(text) if text else {}
            except json.JSONDecodeError:
                return error.code, {}
    return request


def _get(request: Request, path: str, query: dict[str, str]) -> list[dict]:
    status, payload = request("GET", f"{path}?{urllib.parse.urlencode(query)}", None)
    if status != 200:
        raise TestFlightError(f"GET {path} returned HTTP {status}")
    return payload.get("data") or []


def wait_for_build(request: Request, app_id: str, marketing_version: str, build_number: str, *,
                   timeout: float, interval: float, sleep: Callable[[float], None], clock: Callable[[], float]) -> dict:
    """Return the processed build, or raise when processing fails or takes too long."""

    deadline = clock() + timeout
    while True:
        builds = _get(request, "/v1/builds", {
            "filter[app]": app_id, "filter[version]": build_number,
            "filter[preReleaseVersion.version]": marketing_version,
            "fields[builds]": "version,processingState,usesNonExemptEncryption",
        })
        if len(builds) > 1:
            raise TestFlightError(f"{len(builds)} builds match {marketing_version} ({build_number})")
        state = builds[0]["attributes"].get("processingState") if builds else None
        if state == "VALID":
            return builds[0]
        if state in {"FAILED", "INVALID"}:
            raise TestFlightError(f"App Store Connect reports build {marketing_version} ({build_number}) as {state}")
        if clock() >= deadline:
            raise TestFlightError(f"build {marketing_version} ({build_number}) was not processed in time (last state {state or 'not listed'})")
        sleep(interval)


def _add_to_group(request: Request, group: dict, build_id: str) -> None:
    status, _ = request("POST", f"/v1/betaGroups/{group['id']}/relationships/builds", {"data": [{"type": "builds", "id": build_id}]})
    if status not in {200, 204}:
        raise TestFlightError(f"adding the build to {group['attributes'].get('name')!r} returned HTTP {status}")


def deliver(request: Request, bundle_id: str, marketing_version: str, build_number: str, group_name: str | None, *,
            timeout: float = 2400, interval: float = 30, sleep: Callable[[float], None] = time.sleep,
            clock: Callable[[], float] = time.monotonic) -> str:
    """Hand the processed build to the named internal group and return what was done."""

    apps = _get(request, "/v1/apps", {"filter[bundleId]": bundle_id})
    if len(apps) != 1:
        raise TestFlightError(f"expected one app with bundle ID {bundle_id}, found {len(apps)}")
    app_id = apps[0]["id"]
    every_group = _get(request, f"/v1/apps/{app_id}/betaGroups", {"fields[betaGroups]": "name,isInternalGroup,hasAccessToAllBuilds", "limit": "200"})
    groups = [group for group in every_group
              if group["attributes"].get("isInternalGroup") and (not group_name or group["attributes"].get("name") == group_name)]
    if len(groups) != 1:
        wanted = f"named {group_name!r}" if group_name else "(set IOS_TESTFLIGHT_GROUP when there are several)"
        raise TestFlightError(f"expected one internal TestFlight group {wanted}, found {len(groups)}")
    group = groups[0]
    group_name = group["attributes"].get("name")
    build = wait_for_build(request, app_id, marketing_version, build_number, timeout=timeout, interval=interval, sleep=sleep, clock=clock)
    if build["attributes"].get("usesNonExemptEncryption") is not False:
        raise TestFlightError("the build is not marked usesNonExemptEncryption=false and would stop at Missing Compliance")
    if group["attributes"].get("hasAccessToAllBuilds"):
        done = f"build {marketing_version} ({build_number}) is processed; group {group_name!r} receives every build automatically"
    else:
        _add_to_group(request, group, build["id"])
        done = f"build {marketing_version} ({build_number}) added to group {group_name!r}"
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle-id", default="app.mobe.mobile")
    parser.add_argument("--marketing-version", required=True)
    parser.add_argument("--build-number", required=True)
    parser.add_argument("--group", default="")
    parser.add_argument("--timeout", type=float, default=2400)
    args = parser.parse_args(argv)
    key_path, key_id, issuer_id = (os.environ.get(name, "") for name in ("ASC_API_KEY_PATH", "ASC_API_KEY_ID", "ASC_API_ISSUER_ID"))
    if not (key_path and key_id and issuer_id):
        print("ASC_API_KEY_PATH, ASC_API_KEY_ID and ASC_API_ISSUER_ID are required", file=sys.stderr)
        return 2
    request = http_request(lambda: token(key_path, key_id, issuer_id, int(time.time())))
    try:
        print(deliver(request, args.bundle_id, args.marketing_version, args.build_number, args.group or None, timeout=args.timeout))
    except TestFlightError as error:
        print(f"::error title=TestFlight group::{error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
