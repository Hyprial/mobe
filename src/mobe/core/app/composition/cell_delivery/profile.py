"""Read and rename the serving owner's existing user cell under the login lock."""

from pathlib import Path
import sqlite3
import unicodedata

from mobe.core.app.composition.cells.wiring import cell_runtime
from mobe.core.domain.cells.interface import CellRuntimeUnavailable
from mobe.core.domain.cells.kinds.user.interface import user_identity_error
from mobe.core.domain.cells.model import Cell, CellBinding, CellError, CellScope
from mobe.identity import IdentityRecordError, IdentityTransactionLock
from mobe.kernel import IdentityTransactionBusy
from mobe.kernel import DaemonRequestError, PrivateAccessUnsupported, ipc_errors, subject_cell_id

from .approval import _current_login


def _project(cell: Cell) -> dict:
    return {"displayName": cell.name or None, "revision": cell.revision}


def _current(runtime, identity, subject, cell_id) -> Cell:
    cell = runtime.lookup(cell_id)
    if (
        cell is None or cell.cell_id != cell_id or cell.kind != "user" or cell.retired
        or cell.binding != CellBinding.subject(subject) or cell.scope != CellScope.owner()
        or user_identity_error(cell.authority, cell.params, identity)
    ):
        raise CellError("profile-unavailable")
    return cell


def _name(value: str) -> str:
    name = value.strip()
    if not name or len(name) > 64 or any(unicodedata.category(c) in {"Cc", "Cs", "Zl", "Zp"} for c in name):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Invalid display name.", {"field": "displayName"})
    return name


def _profile(app, home, params):
    identity, _ = _current_login(app, home, Path(app.state_dir))
    runtime = cell_runtime(app)
    if runtime is None or runtime.identity != identity:
        raise CellError("profile-unavailable")
    subject = identity.authority.removeprefix("user:")
    cell_id = subject_cell_id("user", subject)
    current = _current(runtime, identity, subject, cell_id)
    if "displayName" not in params:
        return _project(current)
    try:
        saved = runtime.update(cell_id, name=_name(params["displayName"]), expect_revision=params["expectedRevision"])
    except CellError as error:
        if error.code != "stale-revision":
            raise
        latest = _current(runtime, identity, subject, cell_id)
        raise DaemonRequestError("PROFILE_REVISION_CONFLICT", "Profile has changed.", _project(latest)) from error
    return _project(saved)


def owner_profile(app, params):
    """A read cannot create a user cell. Only the cell runtime commits display names."""
    home = Path(app.mobe_home)
    try:
        with IdentityTransactionLock.acquire(home, timeout=0.25):
            return _profile(app, home, params)
    except CellError as error:
        if error.code == "login-stale":
            raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, "A bound owner login is required.") from error
        raise ipc_errors.DaemonUnavailableError("Owner profile unavailable.") from error
    except (
        OSError, sqlite3.Error, CellRuntimeUnavailable, PrivateAccessUnsupported,
        IdentityTransactionBusy, IdentityRecordError, ValueError,
    ) as error:
        raise ipc_errors.DaemonUnavailableError("Owner profile unavailable.") from error
