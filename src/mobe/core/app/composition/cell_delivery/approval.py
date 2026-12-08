"""Record an operator's exact device approval for a serving, authenticated home."""

from contextlib import contextmanager, nullcontext
import hashlib
import json
from pathlib import Path
import sqlite3

from mobe.core.app.onboarding.lifecycle.user_cell import login_cell_status
from mobe.core.domain.cells.kinds.user.interface import DeviceEvent, DevicePairing, DevicePairingPins
from mobe.core.domain.cells.model import CellError
from mobe.core.runtime.ports.interface import HandoffError
from mobe.core.domain.cells.ports import CellIdentity
from mobe.core.edge.adapters.storage.replicated_spaces.interface import OrgFsError
from mobe.core.edge.adapters.storage.user_delivery.interface import SqliteDeliveryRows
from mobe.identity import (
    IdentityRecordError, IdentityTransactionBusy, IdentityTransactionLock, OIDC_IDENTITY_MODE,
    read_identity_snapshot, read_login_generation,
)
from mobe.kernel import DaemonRequestError, PrivateAccessUnsupported, ipc_errors, read_private_file, secure_private_directory, write_private_file_atomic
from .owner import local_signing_identity, signed_local_device_event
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


def _records(fs, directory, identity, event=None, *, pairing=None):
    local = _approved_at_home(directory, identity)
    approved = local.union(pairing.events) if pairing is not None else local

    def authorized_write(target):
        if target != event or target not in local:
            raise CellError("not-authority", "exact device operation has no local approval")
        return nullcontext(identity)

    return OwnerDeviceRecords(
        fs, identity, authorize_write=authorized_write,
        verify_history=lambda actor, events: actor == identity and events == approved,
    )


def _pins(state, identity):
    store = SqliteDeliveryRows(state / "user-device-pairing.sqlite3", DevicePairingPins.tables)
    return DevicePairingPins(store, identity)


def _current_pairing(state, identity):
    if not (state / "user-device-pairing.sqlite3").is_file():
        return None
    return _pins(state, identity).current()


def owner_pairing(app, action, params):
    """Confirm a common starting record under the same login used to approve devices."""
    home, state = Path(app.mobe_home), Path(app.state_dir)
    try:
        with IdentityTransactionLock.acquire(home):
            identity, generation = _current_login(app, home, state)
            if generation != params["loginGeneration"]:
                raise CellError("login-stale", "serving owner login has changed")
            if action == "join":
                pairing = _pins(state, identity).join(params["record"], params["fingerprint"])
            else:
                fs = app._require_orgfs_runtime().facade
                directory = state / "owner-device-approvals"
                device, keys = local_signing_identity(app)
                previous = _current_pairing(state, identity)
                if action == "propose":
                    if device != params["device"] or keys[0] != params["keyId"]:
                        raise HandoffError("the nominated device and key must match this home")
                    if previous is not None:
                        if previous.initial_device != device or previous.initial_key_id != keys[0]:
                            raise HandoffError("this home is already paired to another origin")
                        pairing = previous
                    else:
                        registry = _records(fs, directory, identity).registry()
                        if registry.signing_key(device, keys[0]) != keys[1]:
                            raise HandoffError("the local key is not active in the approved roster")
                        pairing = DevicePairing.propose(identity, device, keys, _approved_at_home(directory, identity))
                elif action == "confirm":
                    if previous is None:
                        candidate = DevicePairing.propose(identity, device, keys, _approved_at_home(directory, identity))
                        registry = _records(fs, directory, identity).registry()
                        if candidate.fingerprint != params["fingerprint"] or registry.signing_key(device, keys[0]) != keys[1]:
                            raise HandoffError("the device or approved roster has changed since the proposal")
                    pairing = _pins(state, identity).confirm(params["record"], params["fingerprint"], local_device=device, keys=keys)
                else:
                    raise HandoffError("unknown owner pairing operation")
            return {"record": pairing.wire(), "fingerprint": pairing.fingerprint}
    except CellError as error:
        code = ipc_errors.CALLER_NOT_AUTHORIZED if error.code == "login-stale" else ipc_errors.INVALID_ARGUMENT
        raise DaemonRequestError(code, error.message) from error
    except HandoffError as error:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from error
    except (OrgFsError, OSError, sqlite3.Error, PrivateAccessUnsupported, IdentityTransactionBusy, IdentityRecordError, ValueError) as error:
        raise DaemonRequestError(ipc_errors.DAEMON_UNAVAILABLE, "Could not verify this home's device pairing.") from error


@contextmanager
def confirmed_roster(app, expected_generation):
    """Hold the owner login while using the current corroborated device history."""
    home, state = Path(app.mobe_home), Path(app.state_dir)
    with IdentityTransactionLock.acquire(home, timeout=0.25):
        identity, generation = _current_login(app, home, state)
        if generation != expected_generation:
            raise CellError("login-stale", "serving device login has changed")
        fs = app._require_orgfs_runtime().facade
        if fs.author != identity.writer:
            raise HandoffError("owner writer is unavailable")
        pairing = _current_pairing(state, identity)
        if pairing is None:
            raise HandoffError("owner device pairing must be confirmed before external delivery")
        registry = _records(fs, state / "owner-device-approvals", identity, pairing=pairing).registry(pairing=pairing)
        yield pairing, registry


def verified_local_registry(app, expected_generation):
    """Verify this home's confirmations for the current login on each read."""
    try:
        with confirmed_roster(app, expected_generation) as (_, registry):
            return registry
    except (CellError, OrgFsError, OSError, sqlite3.Error, PrivateAccessUnsupported, IdentityTransactionBusy,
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
        records = _records(fs, directory, identity, event, pairing=_current_pairing(state, identity))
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
        OSError, sqlite3.Error, PrivateAccessUnsupported, OrgFsError, IdentityTransactionBusy, IdentityRecordError, ValueError,
    ) as error:
        raise DaemonRequestError(ipc_errors.DAEMON_UNAVAILABLE, "Owner-home device approval is unavailable.") from error
