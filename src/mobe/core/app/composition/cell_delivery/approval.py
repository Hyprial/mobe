"""Record an operator's exact device approval for a serving, authenticated home."""

from pathlib import Path

from mobe.core.app.composition.cells.spaces import CellSpaces
from mobe.core.app.onboarding.lifecycle.user_cell import login_cell_status
from mobe.core.domain.cells.kinds.user.interface import DeviceEvent, OwnerDeviceApprovals
from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.ports import CellIdentity
from mobe.core.edge.adapters.storage.replicated_spaces.interface import (
    OrgFsDeviceRecordStore, OrgFsError, PrivateApprovalFiles,
)
from mobe.core.runtime.ports.interface import HandoffError
from mobe.identity import (
    IdentityRecordError, IdentityTransactionBusy, IdentityTransactionLock, OIDC_IDENTITY_MODE,
    read_identity_snapshot, read_login_generation,
)
from mobe.kernel import DaemonRequestError, PrivateAccessUnsupported, ipc_errors
from .owner import signed_local_device_event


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
        approvals = OwnerDeviceApprovals(
            identity, PrivateApprovalFiles(state), OrgFsDeviceRecordStore(fs), CellSpaces(fs),
        )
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
        else:
            registry = approvals.records().registry()
        result = {"device": device, "state": registry.state(device), "scope": "local",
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
        raise ipc_errors.DaemonUnavailableError(error.message) from error
    except (
        OSError, PrivateAccessUnsupported, OrgFsError, IdentityTransactionBusy, IdentityRecordError, ValueError,
    ) as error:
        raise ipc_errors.DaemonUnavailableError("Owner-home device approval is unavailable.") from error
