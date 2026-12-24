"""Apply the owner-approved device roster to the first UC08 receiving selection."""

import sqlite3

from mobe.core.domain.cells.kinds.user.interface import ReceivingDevice
from mobe.core.domain.cells.model import CellError
from mobe.core.edge.adapters.storage.replicated_spaces.interface import OrgFsError
from mobe.core.runtime.ports.interface import HandoffError
from mobe.identity import IdentityRecordError
from mobe.kernel import IdentityTransactionBusy
from mobe.kernel import DaemonRequestError, PrivateAccessUnsupported, ipc_errors

from ..approval import confirmed_roster
from ..owner import OwnerDeviceDelivery


def _initial(app, action, params, pairing, registry):
    if params["fingerprint"] != pairing.fingerprint:
        raise HandoffError("the confirmed pairing fingerprint does not match")
    policy = ReceivingDevice(pairing.initial_device, 1, params["adapter"], params["route"])
    service = OwnerDeviceDelivery(app, lambda: registry)
    cell = service._cell()
    receiver = service.receiver_for_registry(registry)
    rev = params["expectRevision"]
    vote = receiver.paired_initial_vote(cell, pairing, policy, expect_revision=rev, signing_key=service._key(),
                                        selecting=action == "select")
    if vote is None:
        return {"selection": policy.document(), "revision": cell.revision}
    before, approval = vote
    if action == "vote":
        return {"selection": policy.document(), "expectRevision": rev, "approval": approval}
    approvals = dict(params.get("approvals", {}))
    if approvals.setdefault(service.device, approval) != approval:
        raise HandoffError("the submitted local vote differs from the bound receiving selection")
    selected = service.commit_initial(
        cell, before, receiver, policy, approvals, expect_revision=rev, pairing_fingerprint=pairing.fingerprint,
    )
    return {"selection": policy.document(), "revision": selected.revision}


def owner_receiver(app, action, params):
    """Perform a local operator's election while the login and owner-approved roster are bound."""
    if action not in {"vote", "select"}:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Unknown receiving selection operation.")
    try:
        with confirmed_roster(app, params["loginGeneration"]) as (pairing, registry):
            return _initial(app, action, params, pairing, registry)
    except CellError as error:
        code = ipc_errors.CALLER_NOT_AUTHORIZED if error.code == "login-stale" else ipc_errors.INVALID_ARGUMENT
        raise DaemonRequestError(code, error.message) from error
    except HandoffError as error:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from error
    except (OSError, sqlite3.Error, OrgFsError, PrivateAccessUnsupported, IdentityTransactionBusy, IdentityRecordError) as error:
        raise ipc_errors.DaemonUnavailableError("Could not verify or commit the receiving selection.") from error
