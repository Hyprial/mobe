"""Login composition for the mobe user-key issuer.

The credential service is the only component that sees an access token. This
module gives it a narrow action that posts JSON with the bearer and fetches the
public JWKS; the action returns only signed binding/revocation documents.
"""
from __future__ import annotations

import base64
from collections.abc import Callable, Mapping
import hashlib
import logging
from pathlib import Path
import time
from typing import Any

from mobe.core.app.identity.jwks import load_keys
from mobe.core.app.user_key.login_key import ensure_login_user_key
from mobe.kernel import MachineIdentity
from mobe.identity import HttpTransport, IdentityCredentialPort

from .client import IssuerClient, IssuerError
from .login import ensure_login_user_key_and_binding

_LOG = logging.getLogger(__name__)


def _fallback(reason: object) -> None:
    _LOG.warning("user-key binding fallback: %s", type(reason).__name__)


def _key_id(public_key: str) -> str:
    try:
        raw = base64.b64decode(public_key, validate=True)
    except (ValueError, TypeError):
        raise IssuerError("ISSUER_RESPONSE_INVALID") from None
    if len(raw) != 32:
        raise IssuerError("ISSUER_RESPONSE_INVALID")
    return "ed25519:" + hashlib.sha256(raw).hexdigest()[:32]


def user_key_binding(
    identity: IdentityCredentialPort,
    *,
    home: Path,
    issuer: str,
    client_id: str,
    transport: HttpTransport,
    timeout: float = 30.0,
    lock_held: bool = False,
) -> tuple[Callable[..., Mapping[str, Any]], Callable[[], Mapping[str, Any]]]:
    """Return the issue callback and the verified-key cache for one login step.

    ``IssuerClient`` maps every non-200 response (including ``KEY_REVOKED``) to
    the same ``ISSUER_UNAVAILABLE`` error, so a challenge failure cannot be
    narrowed by code. A lookup is therefore attempted for any challenge
    failure. It is safe only because a non-null lookup binding re-raises the
    original challenge error; only a null binding is handed to the revocation
    path.
    """

    keys_holder: dict[str, Mapping[str, Any]] = {}

    def issue_binding(
        *,
        device_uid: str,
        public_key: str,
        subject: str,
        sign: Callable[[str], str],
    ) -> Mapping[str, Any]:
        def action(post_json: Callable[[str, Mapping[str, object]], tuple[int, Any]],
                   get_json: Callable[[str], Any]) -> Mapping[str, Any]:
            keys_holder["keys"] = load_keys(issuer, get_json)
            client = IssuerClient(issuer=issuer, post_json=post_json)
            try:
                challenge = client.challenge(device_uid=device_uid, public_key=public_key)
            except IssuerError as challenge_error:
                try:
                    lookup = client.lookup(subject=subject, key_id=_key_id(public_key))
                except IssuerError:
                    raise challenge_error from None
                if lookup["binding"] is None:
                    return {
                        "binding": None,
                        "revocations": lookup["revocations"],
                    }
                raise challenge_error from None
            binding = client.bind(
                challenge_id=challenge["challengeId"],
                proof=sign(challenge["challenge"]),
            )
            lookup = client.lookup(subject=subject, key_id=binding["keyId"])
            return {
                "binding": binding["binding"],
                "revocations": lookup["revocations"],
            }

        return identity.with_access_token(
            home,
            issuer=issuer,
            client_id=client_id,
            transport=transport,
            action=action,
            timeout=timeout,
            lock_held=lock_held,
        )

    def keys() -> Mapping[str, Any]:
        return keys_holder["keys"]

    return issue_binding, keys


def login_user_key_step(
    *,
    identity_factory: Callable[[], IdentityCredentialPort],
    profile_resolver: Callable[[Path], Any],
    transport: HttpTransport,
    clock: Callable[[], float] = time.time,
    lock_held: bool = False,
) -> Callable[[Path, Path, str, Any, MachineIdentity], Mapping[str, Any]]:
    """Compose the local key step with the credential-service binding step."""

    def step(
        home: Path,
        state_dir: Path,
        owner: str,
        device: Any,
        machine_reading: MachineIdentity,
    ) -> Mapping[str, Any]:
        try:
            profile = profile_resolver(Path(home))
            identity = identity_factory()
        except Exception as error:
            _fallback(error)
            return ensure_login_user_key(
                Path(home), Path(state_dir), owner, device, machine_reading
            )
        try:
            issue_binding, keys = user_key_binding(
                identity,
                home=Path(home),
                issuer=profile.issuer,
                client_id=profile.client_id,
                transport=transport,
                lock_held=lock_held,
            )
            return ensure_login_user_key_and_binding(
                Path(home),
                Path(state_dir),
                owner,
                device,
                issuer=profile.issuer,
                issue_binding=issue_binding,
                keys=keys,
                now=clock,
                identity=machine_reading,
            )
        except Exception as error:
            _fallback(error)
            return ensure_login_user_key(
                Path(home), Path(state_dir), owner, device, machine_reading
            )
        finally:
            identity.close()

    return step
