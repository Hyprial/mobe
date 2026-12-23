# Decision record (Z-5, owner decision 2026-11-18: the daemon owns the first login):
# - The user-signing key a login creates needs nothing from the user's
#   interactive context: no network, no keychain, no terminal.  It is built from
#   the committed owner, the settings ``userId``, the registered device's
#   ``deviceUid`` and the machine fingerprint, which is exactly what the
#   daemon's own signer already composes (``ipc.compose``).  Once the first
#   login runs inside the daemon, this is therefore the daemon's step, reached
#   through the public identity face only (no shell import, no settings parsing
#   of its own: the subject is read through ``read_onboarding_subject``).
# - The answer is a secret-free ``{state, code}`` pair.  The key id and the
#   public key stay in the store; they never travel in a login projection.
# - This local step projects a usable signing key as ``unbound`` with
#   ``USER_KEY_UNBOUND``. Login has a separate path for trusted binding issuance.
# - The caller holds the home identity transaction to fence concurrent login.
#   Startup offline recovery can borrow the existing transaction or acquire it
#   with a bounded wait. This module acquires only the store lock.
"""The login user-key step, run by the daemon over the public identity face."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mobe.kernel import ipc_errors, machine_identity, MachineIdentity
from mobe.identity import IdentityRecordError, UserKey, read_onboarding_subject

__all__ = ["ensure_login_user_key"]


def _unavailable(code: str) -> dict[str, str]:
    return {"state": "unavailable", "code": code}


def ensure_login_user_key(
    home: Path,
    state_dir: Path,
    owner: str,
    device: Any,
    identity: MachineIdentity | None = None,
    *,
    existing_only: bool = False,
) -> dict[str, str]:
    """Create or confirm the local user key for ``owner`` and ``device``.

    Missing prerequisites and store refusals return ``unavailable``.
    Offline recovery lets identity-record I/O failures reach the retry caller.
    """

    if not UserKey.Store.supported():
        return _unavailable(ipc_errors.USER_KEY_UNBOUND)
    device_uid = getattr(device, "device_uid", None)
    if (
        device is None
        or getattr(device, "owner", None) != owner
        or not isinstance(device_uid, str)
        or not device_uid
    ):
        return _unavailable(ipc_errors.USER_KEY_ABSENT)
    try:
        subject = read_onboarding_subject(Path(home))
    except (IdentityRecordError, OSError, ValueError, TypeError, AttributeError) as error:
        if existing_only and (isinstance(error, OSError) or isinstance(error.__cause__, OSError)):
            raise
        return _unavailable(ipc_errors.USER_KEY_ABSENT)
    if subject is None:
        return _unavailable(ipc_errors.USER_KEY_ABSENT)
    try:
        store = UserKey.Store(
            state_dir=Path(state_dir),
            owner=owner,
            subject=subject.user_id,
            device_uid=device_uid,
            identity=identity if identity is not None else machine_identity(),
        )
        from .issuer.state import IssuerState

        revoked = IssuerState(state_dir=Path(state_dir), owner=owner, subject=subject.user_id,
                              issuer=subject.issuer).recovery_revocations()
        result = store.ensure(revoked_key_ids=revoked, existing_only=existing_only)
    except UserKey.Error as error:
        return _unavailable(error.code)
    except (IdentityRecordError, OSError, ValueError, TypeError, AttributeError):
        return _unavailable(ipc_errors.USER_KEY_ABSENT)
    state = "unbound" if result.get("state") == "bound" else str(result.get("state"))
    return {"state": state, "code": ipc_errors.USER_KEY_UNBOUND}
