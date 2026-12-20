"""scripts/build/ios-package/testflight_group.py: the post-upload TestFlight step, without the network.

App Store Connect is replaced by a recorded request function; the token test
signs with a throwaway P-256 key made by the local openssl.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "build" / "ios-package" / "testflight_group.py"
_spec = importlib.util.spec_from_file_location("testflight_group", SCRIPT)
group_step = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(group_step)


class FakeConnect:
    def __init__(self, groups: list[dict], states: list[str | None], encryption: bool | None = False, post_status: int = 204):
        self.groups, self.states, self.encryption, self.post_status = groups, list(states), encryption, post_status
        self.posts: list[tuple[str, dict]] = []

    def __call__(self, method: str, path: str, body: dict | None) -> tuple[int, dict]:
        if method == "POST":
            self.posts.append((path, body))
            return self.post_status, {}
        if path.startswith("/v1/apps?"):
            return 200, {"data": [{"id": "app-1"}]}
        if path.startswith("/v1/apps/app-1/betaGroups?"):
            return 200, {"data": self.groups}
        if path.startswith("/v1/builds?"):
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            if state is None:
                return 200, {"data": []}
            return 200, {"data": [{"id": "build-1", "attributes": {"processingState": state, "usesNonExemptEncryption": self.encryption}}]}
        return 404, {}


def _group(name: str = "mobe testers", internal: bool = True, all_builds: bool = False) -> dict:
    return {"id": f"group-{name}", "attributes": {"name": name, "isInternalGroup": internal, "hasAccessToAllBuilds": all_builds}}


def _deliver(connect: FakeConnect, group: str | None = None, timeout: float = 100) -> str:
    ticks = iter(range(0, 10_000, 30))
    return group_step.deliver(connect, "app.mobe.mobile", "0.5.6", "12.1", group, timeout=timeout, interval=30,
                              sleep=lambda _: None, clock=lambda: next(ticks))


def test_a_group_with_every_build_needs_no_write_once_the_build_is_processed() -> None:
    connect = FakeConnect([_group(all_builds=True)], [None, "PROCESSING", "VALID"])
    assert "receives every build automatically" in _deliver(connect)
    assert connect.posts == []


def test_another_internal_group_gets_the_build_added() -> None:
    connect = FakeConnect([_group("external", internal=False), _group()], ["VALID"])
    assert "added to group 'mobe testers'" in _deliver(connect)
    assert connect.posts == [("/v1/betaGroups/group-mobe testers/relationships/builds", {"data": [{"type": "builds", "id": "build-1"}]})]


def test_a_build_without_the_compliance_answer_is_refused_before_any_write() -> None:
    connect = FakeConnect([_group()], ["VALID"], encryption=None)
    with pytest.raises(group_step.TestFlightError, match="Missing Compliance"):
        _deliver(connect)
    assert connect.posts == []


@pytest.mark.parametrize("groups, name, message", [
    ([_group("a"), _group("b")], None, "set IOS_TESTFLIGHT_GROUP"),
    ([_group("a")], "b", "named 'b'"),
    ([_group("a", internal=False)], None, "found 0"),
])
def test_the_group_must_be_one_internal_group(groups, name, message) -> None:
    with pytest.raises(group_step.TestFlightError, match=message):
        _deliver(FakeConnect(groups, ["VALID"]), name)


def test_processing_failure_timeout_and_a_refused_write_fail() -> None:
    with pytest.raises(group_step.TestFlightError, match="as INVALID"):
        _deliver(FakeConnect([_group()], ["INVALID"]))
    with pytest.raises(group_step.TestFlightError, match="not processed in time"):
        _deliver(FakeConnect([_group()], ["PROCESSING"]), timeout=60)
    with pytest.raises(group_step.TestFlightError, match="HTTP 403"):
        _deliver(FakeConnect([_group()], ["VALID"], post_status=403))


def _pad(text: str) -> str:
    return text + "=" * (-len(text) % 4)


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl is not installed")
def test_the_token_is_an_es256_jwt_with_a_raw_signature(tmp_path: Path) -> None:
    key = tmp_path / "key.p8"
    subprocess.run(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", str(key)], check=True, capture_output=True)
    jwt = group_step.token(str(key), "KEYID", "issuer", 1_000)
    header, claims, signature = jwt.split(".")
    assert json.loads(base64.urlsafe_b64decode(_pad(header))) == {"alg": "ES256", "kid": "KEYID", "typ": "JWT"}
    assert json.loads(base64.urlsafe_b64decode(_pad(claims))) == {"iss": "issuer", "iat": 1_000, "exp": 2_200, "aud": "appstoreconnect-v1"}
    assert len(base64.urlsafe_b64decode(_pad(signature))) == 64


def test_der_conversion_pads_short_components_and_rejects_garbage() -> None:
    der = bytes([0x30, 0x08, 0x02, 0x02, 0x00, 0x81, 0x02, 0x02, 0x01, 0x02])
    assert group_step.der_to_jose(der) == b"\x00" * 31 + b"\x81" + b"\x00" * 30 + b"\x01\x02"
    with pytest.raises(group_step.TestFlightError):
        group_step.der_to_jose(b"not der")

