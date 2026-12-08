"""Record an operator's exact device approval for a serving, authenticated home."""

from contextlib import nullcontext
import hashlib
import json
from pathlib import Path

from mobe.core.app.onboarding.lifecycle.user_cell import login_cell_status
from mobe.core.domain.cells.kinds.user.interface import DeviceEvent
from mobe.core.domain.cells.model import CellError
from mobe.core.runtime.ports.interface import HandoffError
from mobe.core.domain.cells.ports import CellIdentity
from mobe.core.edge.adapters.storage.replicated_spaces.interface import OrgFsError
from mobe.identity import (
    IdentityRecordError, IdentityTransactionBusy, IdentityTransactionLock, OIDC_IDENTITY_MODE,
    read_identity_snapshot, read_login_generation,
)
from mobe.kernel import DaemonRequestError, PrivateAccessUnsupported, ipc_errors, read_private_file, secure_private_directory, write_private_file_atomic
from .owner import signed_local_device_event
from .records import OwnerDeviceRecords


def _approval_name(event: DeviceEvent) -> str:
    return hashlib.sha256(event.signature.encode("ascii")).hexdigest() + ".json"


def _approved_at_home(directory: Path, identity: CellIdentity) -> frozenset[DeviceEvent]:
    approvals = set()
    try:
        secure_private_directory(directory)
    except FileNotFoundError:
        return frozenset()
    for path in directory.glob("*.json"):
        data, _ = read_private_file(path, max_bytes=65536)
        operation = json.loads(data)
        if not isinstance(operation, dict) or set(operation) != {"loginGeneration", "event"}:
            raise CellError("device-history-invalid", "invalid local approval record")
        if type(operation["loginGeneration"]) is not int or operation["loginGeneration"] < 1:
            raise CellError("device-history-invalid", "invalid local approval generation")
        try:
            event = DeviceEvent.read(identity, operation["event"])
        except (CellError, ValueError, TypeError) as error:
            raise CellError("device-history-invalid", "local approval has an invalid signed event") from error
        if path.name != _approval_name(event):
            raise CellError("device-history-invalid", "invalid local approval identity")
        approvals.add(event)
    return frozenset(approvals)


def _current_login(app, home, state):
    current = read_identity_snapshot(home)
    if (
        current.mode != OIDC_IDENTITY_MODE or current.owner != app.owner
        or current.user_id != app.user_id or current.issuer != app.user_issuer
        or login_cell_status(home, state, current) is None
    ):
        raise CellError("login-stale", "current committed owner login is required")
    generation = read_login_generation(home)
    if generation is None:
        raise CellError("login-stale", "current login generation is unavailable")
    return CellIdentity("user:u." + current.user_id, current.issuer, "user:" + current.owner, True), generation


def _records(fs, directory, identity, event=None):
    approved = _approved_at_home(directory, identity)

    def authorized_write(target):
        if target != event or target not in approved:
            raise CellError("not-authority", "exact device operation has no local approval")
        return nullcontext(identity)

    return OwnerDeviceRecords(
        fs, identity, authorize_write=authorized_write,
        verify_history=lambda actor, events: actor == identity and events == approved,
    )


def verified_local_registry(app, expected_generation):
    """Verify this home's confirmations for the current login on each read."""
    home, state = Path(app.mobe_home), Path(app.state_dir)
    try:
        with IdentityTransactionLock.acquire(home, timeout=0.25):
            identity, generation = _current_login(app, home, state)
            if generation != expected_generation:
                raise HandoffError("serving device login has changed")
            fs = app._require_orgfs_runtime().facade
            if fs.author != identity.writer:
                raise HandoffError("owner writer is unavailable")
            return _records(fs, state / "owner-device-approvals", identity).registry()
    except (CellError, OrgFsError, OSError, PrivateAccessUnsupported, IdentityTransactionBusy,
            IdentityRecordError, DaemonRequestError, ValueError) as error:
        raise HandoffError("local device history is unavailable") from error


def _state(app, *, device=None, wire=None, expected_generation=None, nomination=None):
    """Project this home's corroborated state without activating a receiver.

    Each signed event is its own idempotency key. A private approval committed
    before an interrupted OrgFS write retains the exact operation for retry.
    All approved operations must be visible on both sides of the projection.
    """
    home, state = Path(app.mobe_home), Path(app.state_dir)
    with IdentityTransactionLock.acquire(home):
        identity, generation = _current_login(app, home, state)
        fs = app._require_orgfs_runtime().facade
        if fs.author != identity.writer:
            raise CellError("author-mismatch", "owner writer is unavailable")
        directory = state / "owner-device-approvals"
        event = None
        if wire is not None or nomination is not None:
            if expected_generation != generation:
                raise CellError("login-stale", "login generation changed")
            try:
                event = (signed_local_device_event(app, identity, nomination) if nomination is not None
                         else DeviceEvent.read(identity, wire))
            except (CellError, HandoffError) as error:
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from error
            device = event.device
            secure_private_directory(directory, create=not directory.exists())
            path = directory / _approval_name(event)
            if not path.exists():
                operation = {"loginGeneration": generation, "event": event.wire()}
                write_private_file_atomic(path, json.dumps(operation, sort_keys=True).encode(), exclusive=True)
        records = _records(fs, directory, identity, event)
        if event is not None:
            records.append(event.wire())
        result = {"device": device, "state": records.registry().state(device), "scope": "local",
                "loginGeneration": generation}
        if nomination is not None:
            result["event"] = event.wire()
        return result


def local_device_state(app, params):
    try:
        return _state(
            app, device=params.get("device"), wire=params.get("event"),
            expected_generation=params.get("loginGeneration"), nomination=params if "keyId" in params else None,
        )
    except CellError as error:
        if error.code == "login-stale":
            raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, error.message) from error
        raise DaemonRequestError(ipc_errors.DAEMON_UNAVAILABLE, error.message) from error
    except (
        OSError, PrivateAccessUnsupported, OrgFsError, IdentityTransactionBusy, IdentityRecordError, ValueError,
    ) as error:
        raise DaemonRequestError(ipc_errors.DAEMON_UNAVAILABLE, "Owner-home device approval is unavailable.") from error
