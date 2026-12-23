"""Record an operator's exact device approval for a serving, authenticated home."""

from contextlib import contextmanager
from pathlib import Path
import sqlite3

from mobe.core.app.composition.cells.spaces import CellSpaces
from mobe.core.app.onboarding.lifecycle.user_cell import login_cell_status
from mobe.core.domain.cells.kinds.user.interface import (
    DeviceEvent, DevicePairing, DevicePairingPins, OwnerDeviceApprovals,
    delivery_digest, sign_device_proof, verify_device_proof,
)
from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.ports import CellIdentity
from mobe.core.edge.adapters.storage.replicated_spaces.interface import (
    OrgFsDeviceRecordStore, OrgFsError, PrivateApprovalFiles,
)
from mobe.core.edge.adapters.storage.user_delivery.interface import SqliteDeliveryRows
from mobe.core.runtime.ports import StorageError
from mobe.core.runtime.ports.interface import HandoffError
from mobe.identity import (
    IdentityRecordError,
    IdentityTransactionLock,
    OIDC_IDENTITY_MODE,
    read_identity_snapshot,
    read_login_generation,
)
from mobe.kernel import IdentityTransactionBusy
from mobe.kernel import DaemonRequestError, PrivateAccessUnsupported, ipc_errors
from .owner import local_signing_identity, signed_local_device_event


def _unknown_commit_state(error: Exception) -> str | None:
    if getattr(error, "commit_state", None) is not None:
        return str(error.commit_state)
    if isinstance(error, StorageError) and error.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN:
        return str(error.details.get("commitState") or "unknown")
    return None


def _storage_failure(error, message, *, commit_state: str | None = None):
    state = _unknown_commit_state(error) or commit_state
    if state is not None:
        return ipc_errors.SubmitOutcomeUnknownError(
            "the write may or may not be saved; read the device state before writing again",
            {"commitState": state},
        )
    return ipc_errors.DaemonUnavailableError(message)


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


def _approvals(app, state, identity, pairing=None):
    fs = app._require_orgfs_runtime().facade
    return OwnerDeviceApprovals(
        identity, PrivateApprovalFiles(state), OrgFsDeviceRecordStore(fs), CellSpaces(fs),
        paired_events=pairing.events if pairing is not None else (),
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
                        approvals = _approvals(app, state, identity)
                        registry = approvals.records().registry()
                        if registry.signing_key(device, keys[0]) != keys[1]:
                            raise HandoffError("the local key is not active in the approved roster")
                        pairing = DevicePairing.propose(identity, device, keys, approvals.events())
                elif action == "confirm":
                    if previous is None:
                        approvals = _approvals(app, state, identity)
                        candidate = DevicePairing.propose(identity, device, keys, approvals.events())
                        registry = approvals.records().registry()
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
        raise ipc_errors.DaemonUnavailableError("Could not verify this home's device pairing.") from error


class _HistoryAuthority:
    """A signing operation must finish inside the serving login's transaction."""

    def __init__(self, link, pairing, registry, device, keys):
        identity = registry.identity
        if (
            not identity.home_bound or not pairing.confirmation or device != link.local_uid
            or identity.authority != "user:" + link.route.local["uid"]
            or registry.signing_key(device, keys[0]) != keys[1]
        ):
            raise HandoffError("unconfirmed owner device")
        members = []
        for name in sorted((link.local_uid, link.remote_uid)):
            event = registry.active_event(name)
            if event is None:
                raise HandoffError("missing owner device approval")
            members.append([name, event.generation, event.key_id])
        pair = [identity.issuer, identity.authority, pairing.fingerprint, members]
        self.pair_id = delivery_digest(pair)
        self.binding = delivery_digest([*pair, link.grant])
        self._registry = registry
        self._local, self._peer = device, link.remote_uid
        self._keys = keys

    def sign(self, header):
        return sign_device_proof(self._registry, self._local, self._keys, header)

    def verify(self, header, proof):
        if not isinstance(proof, dict) or set(proof) != {"device", "keyId", "signature"}:
            raise HandoffError("invalid history proof")
        verify_device_proof(self._registry, self._peer, proof, header)


class OwnerTransferAccess:
    """Local login fence and metadata store for the private device transport."""

    def __init__(self, app):
        self.app = app

    def progress(self):
        return SqliteDeliveryRows(Path(self.app.state_dir) / "owner-direct.sqlite3", ("owner_progress",))

    def login(self):
        return owner_login(self.app)

    @contextmanager
    def history(self, link):
        try:
            with confirmed_roster(self.app, link.generation) as (pair, registry):
                if registry.identity.issuer != self.app.user_issuer:
                    raise HandoffError("owner issuer changed")
                yield _HistoryAuthority(link, pair, registry, *local_signing_identity(self.app))
        except (CellError, IdentityTransactionBusy, IdentityRecordError, PrivateAccessUnsupported) as error:
            raise HandoffError("owner history unavailable") from error


@contextmanager
def owner_login(app):
    """Fence one private-device commit against logout or a changed serving account."""
    home = Path(app.mobe_home)
    try:
        with IdentityTransactionLock.acquire(home, timeout=0.25):
            _, generation = _current_login(app, home, Path(app.state_dir))
            yield generation
    except (CellError, IdentityTransactionBusy, IdentityRecordError, PrivateAccessUnsupported) as error:
        raise HandoffError("owner login unavailable") from error


@contextmanager
def confirmed_roster(app, expected_generation):
    """Hold the owner login while using the current corroborated device history."""
    home, state = Path(app.mobe_home), Path(app.state_dir)
    with IdentityTransactionLock.acquire(home, timeout=0.25):
        identity, generation = _current_login(app, home, state)
        if generation != expected_generation:
            raise CellError("login-stale", "serving device login has changed")
        pairing = _current_pairing(state, identity)
        if pairing is None:
            raise HandoffError("owner device pairing must be confirmed before external delivery")
        registry = _approvals(app, state, identity, pairing).records().registry(pairing=pairing)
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
    committed = False
    try:
        with IdentityTransactionLock.acquire(home):
            identity, generation = _current_login(app, home, state)
            pairing = _current_pairing(state, identity)
            approvals = _approvals(app, state, identity, pairing)
            if wire is not None or nomination is not None:
                if expected_generation != generation:
                    raise CellError("login-stale", "login generation changed")
                try:
                    event = (signed_local_device_event(app, identity, nomination) if nomination is not None
                             else DeviceEvent.read(identity, wire))
                except (CellError, HandoffError) as error:
                    raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from error
                device = event.device
                registry = approvals.register(event, generation)
                committed = True
            else:
                registry = approvals.records().registry()
            result = {"device": device, "state": registry.state(device), "scope": "local",
                    "loginGeneration": generation}
            if nomination is not None:
                result["event"] = event.wire()
            elif wire is None:
                result["historyVerification"] = (
                    "approval-required" if result["state"] != "active"
                    else "pairing-required" if pairing is None
                    else "local-pairing-recorded"
                )
            return result
    except Exception as error:
        if committed:
            raise StorageError(
                ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "saved"}
            ) from error
        raise


def local_device_state(app, params):
    try:
        return _state(
            app, device=params.get("device"), wire=params.get("event"),
            expected_generation=params.get("loginGeneration"), nomination=params if "keyId" in params else None,
        )
    except CellError as error:
        if error.code == "login-stale":
            raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, error.message) from error
        raise ipc_errors.DaemonUnavailableError(error.message) from error
    except (
        OSError, sqlite3.Error, PrivateAccessUnsupported, StorageError, IdentityTransactionBusy, IdentityRecordError, ValueError,
    ) as error:
        if "event" in params or "keyId" in params:
            raise _storage_failure(error, "Owner-home device approval is unavailable.") from error
        raise ipc_errors.DaemonUnavailableError("Owner-home device approval is unavailable.") from error
