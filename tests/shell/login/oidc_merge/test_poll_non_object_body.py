"""A 2xx device-token answer whose JSON body is not an object is invalid (step 4).

Decision record: ``OidcClient.poll_device_token_once`` must report
``TOKEN_RESPONSE_INVALID`` for a 2xx body that parses as JSON but is not an
object, instead of reaching an ``assert`` (which raises ``AssertionError`` or
is skipped under ``-O``).  The bodies are valid JSON on purpose: a body that is
not JSON at all is parsed as ``{"_raw": ...}`` and already fails as invalid.
"""

from __future__ import annotations

import json

import pytest

from .support import FixedTokenEndpoint


@pytest.mark.parametrize("body", [b"[]", json.dumps("x").encode("utf-8")], ids=["list", "string"])
def test_poll_with_a_non_object_2xx_body_is_token_response_invalid(body: bytes) -> None:
    from mobe.core.domain.cells.kinds.user.onboarding.credentials import (
        DeviceAuthorization,
        OidcClient,
        OidcEndpoints,
    )
    from mobe.identity import AuthProfile, HttpTransport, IdentityError

    with FixedTokenEndpoint(body) as server:
        endpoints = OidcEndpoints(
            device_authorization_endpoint=server.url + "/device",
            token_endpoint=server.url + "/token",
            userinfo_endpoint=server.url + "/userinfo",
        )
        authorization = DeviceAuthorization(
            device_code="device-code-1",
            user_code="USER-CODE",
            verification_uri=server.url + "/verify",
            verification_uri_complete=None,
            expires_in=600,
            interval=0,
        )
        with pytest.raises(IdentityError) as caught:
            OidcClient(HttpTransport()).poll_device_token_once(
                endpoints, AuthProfile(issuer=server.url, client_id="mobe"), authorization
            )
        assert server.hits == ["POST /token"]
    assert caught.value.code == "TOKEN_RESPONSE_INVALID"
