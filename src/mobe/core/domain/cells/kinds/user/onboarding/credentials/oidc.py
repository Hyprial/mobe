"""OIDC device-authorization protocol owned by the credential worker.

Decision: the worker receives only ``AuthProfile`` and trusted proxy/CA data,
builds its own standard-library opener, and returns only public tokens to the
worker state machine.  Access and refresh tokens never cross the worker frame
boundary.  Since step 4 (t1rd 2026-12-08) this is the only OIDC client: the CLI
refresh reaches it through the identity credential service, and the legacy
CLI protocol module was deleted.

Decision (KP-273, t1rd 2026-12-08): the opener never follows an HTTP redirect.
Discovery, device, token and refresh requests all treat a 3xx as
``ISSUER_UNREACHABLE``; the redirect target is never contacted, so it can never
supply the discovery document or a token answer that the refresh single flight
would write back over the stored login.  The CLI refresh uses this client too,
so a 3xx there is ``ISSUER_UNREACHABLE`` as well.

Decision (step 4, t1rd 2026-12-08): the client never reads the environment.
The proxy arrives only as ``HttpTransport.proxy``, chosen at the assembly
points from ``derived_proxy_environment``.  A 2xx device-code answer whose body
is not a JSON object is ``TOKEN_RESPONSE_INVALID``.

Decision (logout revocation, t1rd 2026-12-08): discovery may publish an RFC
7009 ``revocation_endpoint``.  It is optional, so an issuer without one still
completes discovery; a value on another origin than the issuer is treated as
missing.  ``revoke_refresh_token`` posts the RFC 7009 form through the same
redirect-refusing opener and returns only the HTTP status.

Decision (step 5 L1, t1rd 2026-12-08, Q9): ``post_text`` is the one plain-text
POST the invite short link needs.  It goes through the same opener as the
issuer requests, so the short-link POST shares the proxy, the CA bundle and the
refusal of redirects.  It reads at most ``limit`` bytes in chunks against an
absolute ``deadline`` so a service that drips its answer cannot outlive the
caller's budget.  A non-2xx answer is closed unread and only its status is
returned; failures are ``IdentityError`` codes (``HTTP_REDIRECT_REFUSED``,
``HTTP_TIMEOUT``, ``HTTP_RESPONSE_TOO_LARGE``, ``HTTP_UNREACHABLE``) whose
messages never contain the request headers, and the underlying exception is
never chained because the request carries a bearer token.
"""

from __future__ import annotations

import http.client
import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Literal, Mapping
from urllib.parse import urlsplit

from mobe import __version__
from mobe.kernel import is_user_id_segment

from ..ports import AuthProfile, HttpTransport, IdentityError

LOGIN_SCOPE = "openid profile offline_access"
DEVICE_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"
USER_AGENT = f"mobe-login/{__version__}"
_HTTP_TIMEOUT_S = 30.0
_RFC8628_DEFAULT_INTERVAL_S = 5.0
_RFC8628_SLOW_DOWN_INCREMENT_S = 5.0


@dataclass(frozen=True, slots=True)
class DeviceAuthorization:
    device_code: str
    user_code: str
    verification_uri: str
    verification_uri_complete: str | None
    expires_in: int
    interval: int | None


@dataclass(frozen=True, slots=True)
class OidcEndpoints:
    device_authorization_endpoint: str
    token_endpoint: str
    userinfo_endpoint: str
    revocation_endpoint: str | None = None


@dataclass(frozen=True, slots=True)
class DevicePollResult:
    outcome: Literal["pending", "slow_down", "tokens"]
    access_token: str | None = None
    refresh_token: str | None = None


def _origin(url: str) -> tuple[str, str, int] | None:
    split = urlsplit(url)
    if not split.scheme or not split.hostname:
        return None
    default = {"https": 443, "http": 80}.get(split.scheme)
    port = split.port if split.port is not None else default
    if port is None:
        return None
    return (split.scheme, split.hostname.lower(), port)


def _status_hint(status: int) -> str:
    if status == 403:
        return (
            " (HTTP 403 may come from an edge filter in front of the issuer, "
            f"not the issuer itself; the request sent User-Agent {USER_AGENT!r})"
        )
    return ""


def _token_error(status: int, payload: Any, *, where: str) -> IdentityError | None:
    if 200 <= status < 300:
        return None
    if isinstance(payload, dict) and isinstance(payload.get("error"), str):
        error = payload["error"]
        description = payload.get("error_description") or ""
        detail = f"{error}: {description}" if description else error
        return IdentityError(
            "TOKEN_ENDPOINT_ERROR",
            f"token endpoint rejected the {where} request ({detail})",
            data={"status": status, "error": error, "description": description},
        )
    return IdentityError(
        "TOKEN_ENDPOINT_ERROR",
        f"token endpoint answered HTTP {status} for the {where} request"
        f"{_status_hint(status)}",
        data={"status": status},
    )


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """Turn every 3xx into an ``HTTPError`` instead of a second request."""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


class OidcClient:
    """One issuer-facing client built from trusted transport data."""

    def __init__(self, transport: HttpTransport | None = None) -> None:
        handlers: list[urllib.request.BaseHandler] = [_RefuseRedirect()]
        if transport is not None and transport.proxy:
            handlers.append(
                urllib.request.ProxyHandler(
                    {"http": transport.proxy, "https": transport.proxy}
                )
            )
        if transport is not None and transport.ca_bundle:
            context = ssl.create_default_context(cafile=transport.ca_bundle)
            handlers.append(urllib.request.HTTPSHandler(context=context))
        self._opener = urllib.request.build_opener(*handlers)

    def request_json(
        self,
        url: str,
        *,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, Any]:
        body = None
        request_headers = dict(headers or {})
        request_headers.setdefault("User-Agent", USER_AGENT)
        if data is not None:
            body = urllib.parse.urlencode(dict(data)).encode("utf-8")
            request_headers.setdefault(
                "Content-Type", "application/x-www-form-urlencoded"
            )
        request = urllib.request.Request(url, data=body, headers=request_headers)
        try:
            with self._opener.open(
                request, timeout=_HTTP_TIMEOUT_S if timeout is None else timeout
            ) as response:
                status = response.status
                raw = response.read()
        except urllib.error.HTTPError as error:
            if 300 <= error.code < 400:
                error.close()
                raise IdentityError(
                    "ISSUER_UNREACHABLE",
                    f"{url} answered with a redirect (HTTP {error.code}); "
                    "redirects are not followed",
                ) from None
            status = error.code
            raw = error.read()
        except urllib.error.URLError as error:
            raise IdentityError(
                "ISSUER_UNREACHABLE", f"cannot reach {url}: {error.reason}"
            ) from error
        except OSError as error:
            raise IdentityError(
                "ISSUER_UNREACHABLE", f"cannot reach {url}: {error}"
            ) from error
        if not raw:
            return status, None
        try:
            return status, json.loads(raw)
        except json.JSONDecodeError:
            return status, {"_raw": raw.decode("utf-8", "replace")}

    def post_text(
        self,
        url: str,
        body: str,
        *,
        headers: Mapping[str, str],
        deadline: float,
        limit: int,
    ) -> tuple[int, bytes]:
        """POST ``body`` as UTF-8 text; return the status and at most ``limit`` bytes."""

        request_headers = dict(headers)
        request_headers.setdefault("User-Agent", USER_AGENT)
        request_headers.setdefault("Content-Type", "text/plain; charset=utf-8")
        request = urllib.request.Request(
            url, data=body.encode("utf-8"), headers=request_headers, method="POST"
        )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise IdentityError("HTTP_TIMEOUT", f"no time left to reach {url}")
        failure: str | None = None
        try:
            with self._opener.open(request, timeout=remaining) as response:
                status = response.status
                if response.geturl() != url:
                    raise IdentityError(
                        "HTTP_REDIRECT_REFUSED", f"{url} answered from another URL"
                    )
                if not 200 <= status < 300:
                    return status, b""
                return status, _read_bounded(response, deadline, limit, url)
        except IdentityError:
            raise
        except urllib.error.HTTPError as error:
            error.close()
            if 300 <= error.code < 400:
                failure = "HTTP_REDIRECT_REFUSED"
            else:
                return error.code, b""
        except (urllib.error.URLError, OSError, http.client.HTTPException):
            failure = "HTTP_TIMEOUT" if time.monotonic() >= deadline else "HTTP_UNREACHABLE"
        raise IdentityError(failure, f"POST {url} failed ({failure})")

    def fetch_endpoints(
        self, profile: AuthProfile, *, timeout: float | None = None
    ) -> OidcEndpoints:
        url = f"{profile.issuer}/.well-known/openid-configuration"
        status, discovery = self.request_json(url, timeout=timeout)
        if status != 200:
            raise IdentityError(
                "DISCOVERY_UNAVAILABLE",
                f"discovery request failed with HTTP {status}: {url}"
                f"{_status_hint(status)}",
            )
        return self._validate_endpoints(discovery, profile)

    def _validate_endpoints(
        self, discovery: Any, profile: AuthProfile
    ) -> OidcEndpoints:
        if not isinstance(discovery, dict):
            raise IdentityError(
                "DISCOVERY_INVALID", "discovery document is not a JSON object"
            )
        reported = discovery.get("issuer")
        if reported != profile.issuer:
            raise IdentityError(
                "ISSUER_MISMATCH",
                f"discovery issuer {reported!r} does not equal the profile's "
                f"issuer {profile.issuer!r} (byte-for-byte); refusing to continue",
                data={"discoveryIssuer": reported, "profileIssuer": profile.issuer},
            )
        issuer_origin = _origin(profile.issuer)
        if issuer_origin is None:
            raise IdentityError(
                "PROFILE_ISSUER_INVALID",
                f"profile issuer is not an absolute URL: {profile.issuer!r}",
            )
        endpoints = {}
        for key in (
            "device_authorization_endpoint",
            "token_endpoint",
            "userinfo_endpoint",
        ):
            value = discovery.get(key)
            if not isinstance(value, str) or not value:
                raise IdentityError(
                    "DISCOVERY_INVALID", f"discovery has no usable {key}"
                )
            if _origin(value) != issuer_origin:
                raise IdentityError(
                    "ENDPOINT_ORIGIN_MISMATCH",
                    f"{key} {value!r} is not on the issuer's origin "
                    f"{profile.issuer!r}; refusing to continue",
                    data={key: value, "issuer": profile.issuer},
                )
            endpoints[key] = value
        revocation = discovery.get("revocation_endpoint")
        if isinstance(revocation, str) and _origin(revocation) == issuer_origin:
            endpoints["revocation_endpoint"] = revocation
        return OidcEndpoints(**endpoints)

    def revoke_refresh_token(
        self,
        url: str,
        *,
        token: str,
        client_id: str,
        timeout: float | None = None,
    ) -> int:
        """POST one RFC 7009 revocation; return the HTTP status, never the body."""

        status, _payload = self.request_json(
            url,
            data={
                "token": token,
                "token_type_hint": "refresh_token",
                "client_id": client_id,
            },
            timeout=timeout,
        )
        return status

    def request_device_authorization(
        self,
        endpoints: OidcEndpoints,
        profile: AuthProfile,
        *,
        scope: str | None = None,
    ) -> DeviceAuthorization:
        status, payload = self.request_json(
            endpoints.device_authorization_endpoint,
            data={"client_id": profile.client_id, "scope": scope or LOGIN_SCOPE},
        )
        error = _token_error(status, payload, where="device authorization")
        if error is not None:
            raise error
        if not isinstance(payload, dict):
            raise IdentityError(
                "DEVICE_AUTH_INVALID", "device authorization body invalid"
            )
        device_code = payload.get("device_code")
        user_code = payload.get("user_code")
        verification_uri = payload.get("verification_uri")
        for name, value in (
            ("device_code", device_code),
            ("user_code", user_code),
            ("verification_uri", verification_uri),
        ):
            if not isinstance(value, str) or not value:
                raise IdentityError(
                    "DEVICE_AUTH_INVALID",
                    f"device authorization response has no usable {name}",
                )
        expires_in = payload.get("expires_in")
        if (
            not isinstance(expires_in, int)
            or isinstance(expires_in, bool)
            or expires_in <= 0
        ):
            raise IdentityError(
                "DEVICE_AUTH_INVALID",
                "device authorization expires_in must be a positive integer; "
                f"got {expires_in!r}",
            )
        interval = payload.get("interval")
        if interval is not None and (
            not isinstance(interval, int)
            or isinstance(interval, bool)
            or interval < 0
        ):
            raise IdentityError(
                "DEVICE_AUTH_INVALID",
                "device authorization interval must be a non-negative integer; "
                f"got {interval!r}",
            )
        complete = payload.get("verification_uri_complete")
        if complete is not None and not isinstance(complete, str):
            complete = None
        return DeviceAuthorization(
            device_code=device_code,
            user_code=user_code,
            verification_uri=verification_uri,
            verification_uri_complete=complete or None,
            expires_in=expires_in,
            interval=interval,
        )

    def poll_device_token_once(
        self,
        endpoints: OidcEndpoints,
        profile: AuthProfile,
        authorization: DeviceAuthorization,
    ) -> DevicePollResult:
        try:
            status, payload = self.request_json(
                endpoints.token_endpoint,
                data={
                    "grant_type": DEVICE_GRANT_TYPE,
                    "client_id": profile.client_id,
                    "device_code": authorization.device_code,
                },
            )
        except IdentityError:
            raise
        if 200 <= status < 300 and isinstance(payload, dict):
            access = payload.get("access_token")
            if not isinstance(access, str) or not access:
                raise IdentityError(
                    "TOKEN_RESPONSE_INVALID",
                    "token response has no usable access_token",
                )
            refresh = payload.get("refresh_token")
            if not isinstance(refresh, str) or not refresh:
                raise IdentityError(
                    "TOKEN_RESPONSE_INVALID",
                    "token response has no usable refresh_token; login cannot "
                    "persist a credential without one (scope includes "
                    "offline_access)",
                )
            return DevicePollResult(
                outcome="tokens", access_token=access, refresh_token=refresh
            )
        error = _token_error(status, payload, where="device code")
        if error is None:
            raise IdentityError(
                "TOKEN_RESPONSE_INVALID", "unexpected token response"
            )
        code = error.data.get("error")
        if code == "authorization_pending":
            return DevicePollResult(outcome="pending")
        if code == "slow_down":
            return DevicePollResult(outcome="slow_down")
        if code == "access_denied":
            raise IdentityError(
                "ACCESS_DENIED",
                "the authorization request was denied; nothing was written",
                data=error.data,
            )
        if code == "expired_token":
            raise IdentityError(
                "DEVICE_CODE_EXPIRED",
                "the device code expired; re-run mobe login. If you signed "
                "in with Feishu, that sign-in now approves this device",
                data=error.data,
            )
        raise error

    def fetch_userinfo(
        self, endpoints: OidcEndpoints, access_token: str
    ) -> tuple[str, str]:
        status, payload = self.request_json(
            endpoints.userinfo_endpoint,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if status != 200:
            error = _token_error(status, payload, where="userinfo")
            raise error or IdentityError(
                "USERINFO_UNAVAILABLE",
                f"userinfo answered HTTP {status}{_status_hint(status)}",
            )
        if not isinstance(payload, dict):
            raise IdentityError(
                "USERINFO_INVALID", "userinfo response is not an object"
            )
        username = payload.get("preferred_username")
        if not isinstance(username, str) or not username.strip():
            raise IdentityError(
                "USERNAME_MISSING",
                "userinfo carried no non-empty preferred_username; this issuer "
                "or application does not expose the claim mobe uses for the "
                "owner (requires scope 'profile' and the application allowing "
                "the Name token field)",
                data={"claims": sorted(payload)},
            )
        subject = payload.get("sub")
        if not isinstance(subject, str) or not subject:
            raise IdentityError(
                "USER_ID_MISSING",
                "userinfo carried no non-empty sub; the immutable user id is "
                "required and nothing was written",
                data={"claims": sorted(payload)},
            )
        if ":" in subject or any(
            character.isspace() or ord(character) < 0x20 or ord(character) == 0x7F
            for character in subject
        ):
            raise IdentityError(
                "USER_ID_INVALID",
                "userinfo sub is not a valid address segment; it must contain "
                "no colon, whitespace, or control characters, and nothing was "
                "written",
            )
        if not is_user_id_segment(f"u.{subject}"):
            raise IdentityError(
                "USER_ID_INVALID",
                "OIDC issuer returned an id format mobe does not "
                "recognise; an administrator must extend the user-id predicate "
                "before this identity can log in, and nothing was written",
            )
        return username.strip(), subject


def _read_bounded(response: Any, deadline: float, limit: int, url: str) -> bytes:
    chunks: list[bytes] = []
    total = 0
    read = getattr(response, "read1", response.read)
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise IdentityError("HTTP_TIMEOUT", f"{url} answered too slowly")
        _set_socket_timeout(response, remaining)
        try:
            chunk = read(min(1024, limit + 1 - total))
        except (TimeoutError, socket.timeout):
            raise IdentityError("HTTP_TIMEOUT", f"{url} answered too slowly") from None
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > limit:
            raise IdentityError("HTTP_RESPONSE_TOO_LARGE", f"{url} answered over {limit} bytes")
        chunks.append(chunk)


def _set_socket_timeout(response: Any, remaining: float) -> None:
    raw = getattr(getattr(response, "fp", None), "raw", None)
    sock = getattr(raw, "_sock", None)
    if sock is not None:
        try:
            sock.settimeout(remaining)
        except OSError:
            return


def interval_after_slow_down(current: float) -> float:
    return current + _RFC8628_SLOW_DOWN_INCREMENT_S


def initial_interval(authorization: DeviceAuthorization) -> float:
    if authorization.interval is None:
        return _RFC8628_DEFAULT_INTERVAL_S
    return max(float(authorization.interval), 0.0)


__all__ = [
    "DEVICE_GRANT_TYPE",
    "LOGIN_SCOPE",
    "USER_AGENT",
    "DeviceAuthorization",
    "DevicePollResult",
    "OidcClient",
    "OidcEndpoints",
    "initial_interval",
    "interval_after_slow_down",
]
