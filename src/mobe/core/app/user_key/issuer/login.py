"""Daemon-side login binding: obtain, verify, persist, and mark a user key bound.

The issuer access token stays inside the identity credential service; this
module receives only the signed binding and revocation documents. A local key
is marked bound only after both documents verify against the issuer JWKS and
the recorded binding matches this device, subject, owner, and public key.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mobe.kernel import ipc_errors, machine_identity, MachineIdentity
from mobe.identity import UserKey, read_onboarding_subject

from .state import IssuerState


def _proof(private_key: str, challenge: str) -> str:
    raw = base64.b64decode(private_key, validate=True)
    if len(raw) != 32:
        raise UserKey.Error(ipc_errors.USER_KEY_QUARANTINED)
    signature = Ed25519PrivateKey.from_private_bytes(raw).sign(challenge.encode("utf-8"))
    return base64.b64encode(signature).decode("ascii")


def _unbound(code: str = ipc_errors.USER_KEY_UNBOUND) -> dict[str, str]:
    return {"state": "unbound", "code": code}


def _unavailable(code: str = ipc_errors.USER_KEY_ABSENT) -> dict[str, str]:
    return {"state": "unavailable", "code": code}


def ensure_login_binding(
    home: Path,
    state_dir: Path,
    owner: str,
    device: Any,
    *,
    issuer: str,
    issue_binding: Callable[..., Mapping[str, Any]],
    keys: Callable[[], Mapping[str, Any]],
    subject: str,
    now: float | Callable[[], float],
    identity: MachineIdentity | None = None,
) -> dict[str, str | None]:
    """Fetch and verify a binding after the local user key exists.

    Never raises for a missing prerequisite or issuer failure; login continues
    with ``unbound`` and the next login retries. A verified binding is recorded
    before the local record is marked bound. A caller-supplied clock is read
    once after the issuer response and key snapshot are available.
    """
    device_uid = getattr(device, "device_uid", None)
    if (not isinstance(device_uid, str) or not device_uid
            or getattr(device, "owner", None) != owner):
        return _unbound(ipc_errors.USER_KEY_ABSENT)
    try:
        store = UserKey.Store(
            state_dir=Path(state_dir),
            owner=owner,
            subject=subject,
            device_uid=device_uid,
            identity=identity if identity is not None else machine_identity(),
        )
        state = IssuerState(
            state_dir=Path(state_dir), owner=owner, subject=subject, issuer=issuer
        )
        store.ensure(revoked_key_ids=state.recovery_revocations())
        record = store.load_for_signing()
        answer = issue_binding(
            device_uid=record.device_uid,
            public_key=record.public_key,
            subject=subject,
            sign=lambda challenge: _proof(record.private_key, challenge),
        )
        if not isinstance(answer, Mapping):
            return _unbound()
        binding_token = answer.get("binding")
        revocation_token = answer.get("revocations")
        if not isinstance(revocation_token, str):
            return _unbound()
        key_snapshot = keys()
        verified_at = now() if callable(now) else now
        revoked = UserKey.verify_revocations(
            revocation_token, issuer=issuer, keys=key_snapshot, now=verified_at
        )
        if revoked.sub != subject:
            return _unbound()
        store.apply_revocations(revoked.revoked_key_ids)
        if not state.record_revocation(
            revoked=revoked, revocation_token=revocation_token
        ):
            return _unbound()
        if record.key_id in revoked.revoked_key_ids:
            return _unbound()
        if not isinstance(binding_token, str):
            return _unbound()
        binding = UserKey.verify_binding(
            binding_token, issuer=issuer, keys=key_snapshot, now=verified_at
        )
        if (binding.owner != owner or binding.sub != subject
                or binding.device_uid != record.device_uid
                or binding.key_id != record.key_id
                or binding.public_key != record.public_key):
            return _unbound()
        if not state.record(
            binding=binding,
            binding_token=binding_token,
            revoked=revoked,
            revocation_token=revocation_token,
        ):
            return _unbound()
        store.mark_bound(record.key_id)
        return {"state": "bound", "code": None}
    except UserKey.Error as error:
        return _unbound(error.code)
    except Exception:
        return _unbound()


def ensure_login_user_key_and_binding(
    home: Path,
    state_dir: Path,
    owner: str,
    device: Any,
    *,
    issuer: str,
    issue_binding: Callable[..., Mapping[str, Any]],
    keys: Callable[[], Mapping[str, Any]],
    now: float | Callable[[], float],
    identity: MachineIdentity,
) -> dict[str, str | None]:
    """Local key creation followed by the optional online binding step."""
    from ..login_key import ensure_login_user_key

    local = ensure_login_user_key(home, state_dir, owner, device, identity)
    if local.get("state") == "unavailable":
        return local
    try:
        subject = read_onboarding_subject(Path(home))
    except Exception:
        subject = None
    if subject is None:
        return _unavailable()
    return ensure_login_binding(
        home,
        state_dir,
        owner,
        device,
        issuer=issuer,
        issue_binding=issue_binding,
        keys=keys,
        subject=subject.user_id,
        now=now,
        identity=identity,
    )
