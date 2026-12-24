# Decision record (P2 BetterAuth mailbox org policy & org.address, 2026-12-09):
# - Public policy lives in ``directory/org.json`` (``ORG_META_DOC``):
#   ``acceptRequests`` (default False) and ``requestMailbox``
#   (``{issuer, mailboxId}`` only; never stores capabilities or secrets).
# - ``prepare_request_policy_set`` and ``commit_request_policy_set`` run inside
#   ``OrgCellActor`` turns and perform only local ACL, lifecycle, and OrgFS
#   checks/writes: no sidecar ``membership-status`` calls, no private mailbox
#   store locks, no credential lookups, and no worker notifications inside
#   actor turns.
# - ``policy_operation_lock`` serializes end-to-end policy prepare-to-commit
#   transitions per org outside actor turns with an independent bounded lock
#   (separate from ``store.mailbox_space_lock`` to avoid reentrancy),
#   preventing concurrent enables from creating two mailboxes or close-vs-enable
#   interleavings from publishing a closed mailbox.
# - ``create_mailbox(org_id)`` passes only ``space_id`` (never org name or
#   authorityServerPublic).  Uncommitted remote creations are recovered via
#   ``lookup_mailbox_for_org(space_id)`` so retries reuse the existing mailbox.
# - Closing ``acceptRequests`` writes only ``acceptRequests: False`` and keeps
#   ``requestMailbox`` open so existing members' new devices can still join.
#   Only organization deletion closes the mailbox.
# - A private record saved before its directory commit names the published
#   mailbox it replaces, so backfill can finish that commit (2026-12-24).
# - While an authority waits for its organization to sync, ``org.address``
#   answers only from a readable directory that accepts requests (2026-12-24).
# - A saved mailbox is reused only after the issuer confirms it is open
#   (2026-12-21); issuer and local failures carry ``{phase, reason}``.
"""Org-cell join-request policy, public address read, and actor-safe transitions."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import threading
import time
from typing import TYPE_CHECKING, Any

from mobe.core.runtime.ports import Scope, TailnetRow
from mobe.identity import (
    ACTION_INVITE,
    ACTION_READ,
    MailboxError,
    ORG_META_DOC,
    RESOURCE_DIRECTORY_ALL,
    RESOURCE_ORG_MEMBERS,
    org_space_name,
)
from mobe.core.domain.cells.kinds.user.interface import (
    MailboxCapabilityMissing,
    MailboxNotLoggedIn,
    MailboxPrincipalMismatch,
    MailboxRateLimited,
)
from mobe.kernel import FileLockBusy, ProcessFileLock, ipc_errors

from .address import (
    OrgAddressV2,
    encode_address_v2,
    validate_issuer,
    validate_mailbox_id,
    validate_nodekey,
    validate_org_id,
    validate_org_name,
)
from .invitations.upkeep import INVITE_PREFIX, forget_closed_mailbox, mailbox_is_gone, reclaim_one, releasing
from .ports import (
    MailboxCapacityReached, MailboxCreated, MailboxCreationThrottled, RequestMailboxPorts, login_busy_text,
    mailbox_failure_cause,
)
from .store import (
    MailboxStoreError,
    forget_replaced_mailbox,
    mailbox_space_lock,
    read_private_mailbox,
    write_private_mailbox,
)

if TYPE_CHECKING:
    from ..service import OrgNetworkError

_NON_ACTIVE_STATES = frozenset({"creating", "partial", "deleted"})
_POLICY_OP_TIMEOUT_SECONDS = 30.0
_PROBE_SECONDS = 10.0
_POLICY_OP_GUARD = threading.Lock()
_POLICY_OP_LOCKS: dict[str, list[Any]] = {}


@contextmanager
def policy_operation_lock(
    home: Path, org: str, *, timeout: float | None = None
) -> Iterator[None]:
    """Serialize prepare-execute-commit policy transitions per org outside actor turns."""

    from ..service import OrgNetworkError

    wait_seconds = _POLICY_OP_TIMEOUT_SECONDS if timeout is None else timeout
    key = f"{Path(home)}:{org}"
    with _POLICY_OP_GUARD:
        entry = _POLICY_OP_LOCKS.get(key)
        if entry is None:
            entry = [threading.Lock(), 0]
            _POLICY_OP_LOCKS[key] = entry
        entry[1] += 1
        lock: threading.Lock = entry[0]
    acquired = False
    try:
        acquired = lock.acquire(timeout=wait_seconds)
        if not acquired:
            raise OrgNetworkError(
                "AUTHORITY_UNREACHABLE",
                f"policy operation lock timed out for org {org!r}",
            )
        locks_dir = Path(home) / "state" / "org" / "request-mailbox" / "policy-locks"
        digest = hashlib.sha256(org.encode("utf-8")).hexdigest()
        try:
            locks_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            flock = ProcessFileLock(locks_dir / f"org-{digest}.lock")
            flock.acquire(timeout=wait_seconds)
        except (FileLockBusy, OSError, TimeoutError) as error:
            raise OrgNetworkError(
                "AUTHORITY_UNREACHABLE",
                f"policy operation file lock unavailable for org {org!r}",
            ) from error
        try:
            yield
        finally:
            flock.release()
    finally:
        if acquired:
            lock.release()
        with _POLICY_OP_GUARD:
            entry[1] -= 1
            if entry[1] == 0 and _POLICY_OP_LOCKS.get(key) is entry:
                del _POLICY_OP_LOCKS[key]


@dataclass(frozen=True, slots=True)
class RequestPolicyPlan:
    """Local pre-check output enabling port I/O outside any OrgCellActor turn."""

    org: str
    space_id: str
    tailnet_id: str
    org_state: str
    accept: bool | None
    issuer: str | None
    mailbox_id: str | None
    action: str


def authority_server_public(service: Any, tailnet_id: str) -> str:
    """Resolve the active authority's ``serverPublic`` for ``tailnet_id``."""

    from ..service import OrgNetworkError

    snapshot = service._tailnet_status(service._bind_scope(Scope(local_scope_id=tailnet_id)))
    if snapshot.source == "unavailable":
        raise OrgNetworkError("MEMBERSHIP_NOT_INITIALIZED", "Tailnet sidecar unavailable.")
    return _authority_key(snapshot.tailnet(tailnet_id), tailnet_id)


def _authority_key(row: TailnetRow | None, tailnet_id: str) -> str:
    from ..service import OrgNetworkError

    if row is not None and row.closed is True:
        raise OrgNetworkError(
            ipc_errors.ORG_ALREADY_DELETED,
            f"tailnet {tailnet_id!r} is closed; the organization was deleted",
        )
    authority = row.authority_device_id if row is not None else None
    for member in (row.members if row is not None else ()):
        if member.device_id == authority and member.state == "active":
            try:
                return validate_nodekey(member.server_public)
            except ValueError:
                pass
    raise OrgNetworkError(
        "MEMBERSHIP_NOT_INITIALIZED",
        f"tailnet {tailnet_id!r} has no known authority key on this device",
    )


def _read_org_meta(fs: Any, space_id: str) -> dict[str, Any] | None:
    from ..binding import OrgFsError

    try:
        raw = fs.read_text(space_id, ORG_META_DOC)
        text = raw[0] if isinstance(raw, tuple) else raw
    except (OrgFsError, OSError, ValueError):
        return None
    try:
        record = json.loads(text)
    except ValueError:
        return None
    return record if isinstance(record, dict) else None


def read_accept_requests(fs: Any, space_id: str) -> bool:
    """Read ``acceptRequests`` from ``directory/org.json``; fail closed to False."""

    record = _read_org_meta(fs, space_id)
    if record is None or record.get("state") in _NON_ACTIVE_STATES:
        return False
    return record.get("acceptRequests") is True


def read_request_mailbox_ref(fs: Any, space_id: str) -> tuple[str, str] | None:
    """Read public ``(issuer, mailboxId)`` from ``directory/org.json`` when valid."""

    record = _read_org_meta(fs, space_id)
    if record is None or record.get("state") in _NON_ACTIVE_STATES:
        return None
    raw = record.get("requestMailbox")
    if not isinstance(raw, dict):
        return None
    try:
        return validate_issuer(raw.get("issuer")), validate_mailbox_id(raw.get("mailboxId"))
    except ValueError:
        return None


def _directory_space_id(fs: Any, org: str) -> str | None:
    from ..binding import resolve_org_directory_space

    try:
        directory_space, _reason = resolve_org_directory_space(fs, org)
    except ValueError:
        return None
    return None if directory_space is None else directory_space.space_id


def org_accept_requests(fs: Any, org: str) -> bool:
    """Read ``acceptRequests`` for ``org`` by name; fail closed to False."""

    space_id = _directory_space_id(fs, org)
    return False if space_id is None else read_accept_requests(fs, space_id)


def org_request_mailbox_open(fs: Any, org: str) -> bool | None:
    """Whether ``org`` publishes a request mailbox; None when its directory cannot say."""

    space_id = _directory_space_id(fs, org)
    if space_id is None:
        return None
    record = _read_org_meta(fs, space_id)
    if record is None or record.get("state") in _NON_ACTIVE_STATES:
        return None
    return read_request_mailbox_ref(fs, space_id) is not None


def require_waiting_address(fs: Any, space_id: str, org: str) -> None:
    """Gate ``org.address`` of an authority still waiting for its organization to sync."""

    from ..service import OrgNetworkError

    record = _read_org_meta(fs, space_id)
    if record is None:
        raise OrgNetworkError("AUTHORITY_UNREACHABLE", f"org {org!r} is still syncing")
    if record.get("state") in _NON_ACTIVE_STATES or record.get("acceptRequests") is not True:
        raise OrgNetworkError(ipc_errors.ORG_REQUESTS_CLOSED, f"org {org!r} is not accepting join requests")


def _org_address_payload(service: Any, org: str, *, require_accept: bool) -> dict[str, Any] | None:
    from ..binding import OrgFsError
    from ..create.sub_org import effective_tailnet_id
    from ..service import OrgNetworkError, read_left_orgs

    validate_org_name(org)
    if service._network_isolated:
        raise OrgNetworkError("MEMBERSHIP_NOT_INITIALIZED", "Tailnet sidecar unavailable.")
    if org in set(read_left_orgs(service._home)):
        raise OrgFsError("unknown-space", {"org": org, "space": org_space_name(org)})
    space = service._require_space(org)
    state = service._org_state(org)
    if state == "deleted":
        raise OrgNetworkError(
            ipc_errors.ORG_ALREADY_DELETED,
            f"org {org!r} is deleted; its rows are inert history",
        )
    if state in {"creating", "partial"}:
        raise OrgNetworkError("ORG_ACTION_NOT_AUTHORIZED", f"org {org!r} is {state}")
    service._require_allows(org=org, action=ACTION_READ, resource=RESOURCE_DIRECTORY_ALL)
    mailbox_ref = read_request_mailbox_ref(service._fs, space.space_id)
    if require_accept:
        if mailbox_ref is None or not read_accept_requests(service._fs, space.space_id):
            raise OrgNetworkError(
                ipc_errors.ORG_REQUESTS_CLOSED,
                f"org {org!r} is not accepting join requests",
            )
    elif mailbox_ref is None:
        return None
    issuer, mailbox_id = mailbox_ref
    try:
        org_id = validate_org_id(space.space_id)
    except ValueError as error:
        raise OrgNetworkError(
            ipc_errors.ORG_REQUESTS_CLOSED, "The organization directory has no committed UUID."
        ) from error
    tailnet_id = effective_tailnet_id(service._fs, service._home, org, space_id=space.space_id)
    server_public = authority_server_public(service, tailnet_id)
    return {
        "org": org,
        "issuer": issuer,
        "mailboxId": mailbox_id,
        "authorityServerPublic": server_public,
        "address": encode_address_v2(OrgAddressV2(org_id, issuer, mailbox_id, server_public)),
    }


def org_mailbox_locator(service: Any, org: str) -> dict[str, Any] | None:
    """Build the organization's mailbox locator without checking ``acceptRequests``."""

    return _org_address_payload(service, org, require_accept=False)


def org_address(service: Any, org: str) -> dict[str, Any]:
    """Read-only public address of ``org`` (member/admin/owner allowed)."""

    payload = _org_address_payload(service, org, require_accept=True)
    assert payload is not None
    return payload


def _resolve_deployed_issuer(service: Any, ports: RequestMailboxPorts | None) -> str:
    from ..service import OrgNetworkError

    raw: str | None = None
    if ports is not None and ports.deployed_issuer is not None:
        raw = ports.deployed_issuer()
    if not raw:
        getter = getattr(service, "_deployed_issuer", None)
        if callable(getter):
            raw = getter()
    try:
        return validate_issuer(raw)
    except ValueError as error:
        raise OrgNetworkError(
            "AUTHORITY_UNREACHABLE",
            "deployed BetterAuth issuer is not configured",
        ) from error


def _require_ports(service: Any) -> RequestMailboxPorts:
    from ..service import OrgNetworkError

    ports = getattr(service, "_request_mailbox_ports", None)
    if ports is None:
        raise OrgNetworkError(
            ipc_errors.SERVICE_UNAVAILABLE,
            "BetterAuth mailbox ports are not configured on this daemon",
        )
    return ports


def _lookup_recovered(ports: RequestMailboxPorts, space_id: str, issuer: str) -> str | None:
    lookup = getattr(ports.mailbox, "lookup_mailbox_for_org", None)
    if not callable(lookup):
        return None
    found = lookup(space_id)
    if found is None:
        return None
    try:
        found_issuer = validate_issuer(found.issuer)
        found_id = validate_mailbox_id(found.mailbox_id)
    except ValueError:
        return None
    return found_id if found_issuer == issuer else None


def _require_authority_device(service: Any, org: str, space_id: str) -> None:
    if getattr(service, "_network_isolated", False):
        return
    checker = getattr(service, "require_roster_write_authority", None)
    if callable(checker):
        checker(org, space_id)


def _require_live_mailbox_authority(service: Any, org: str, tailnet_id: str) -> TailnetRow:
    from ..service import OrgNetworkError

    if getattr(service, "_network_isolated", False):
        raise OrgNetworkError("MEMBERSHIP_NOT_INITIALIZED", "Tailnet sidecar unavailable.")
    status_fn = getattr(service, "_tailnet_status", None)
    bind_fn = getattr(service, "_bind_scope", None)
    if not callable(status_fn) or not callable(bind_fn):
        raise OrgNetworkError("ORG_ACTION_NOT_AUTHORIZED", f"org {org!r} tailnet authority unavailable")
    snapshot = status_fn(bind_fn(Scope(local_scope_id=tailnet_id)))
    if snapshot.source == "unavailable":
        raise OrgNetworkError("MEMBERSHIP_NOT_INITIALIZED", "Tailnet sidecar unavailable.")
    table = snapshot.tailnet(tailnet_id)
    if table is None:
        raise OrgNetworkError(
            "ORG_ACTION_NOT_AUTHORIZED",
            f"org {org!r} tailnet authority table is missing on this device",
        )
    if table.closed is True:
        raise OrgNetworkError("ORG_ACTION_NOT_AUTHORIZED", f"org {org!r} tailnet is closed")
    node_id = getattr(service, "_node_id", None)
    if table.role != "authority" or (
        isinstance(node_id, str) and node_id and table.authority_device_id != node_id
    ):
        raise OrgNetworkError(
            "ORG_ACTION_NOT_AUTHORIZED",
            f"Invitations and join requests of org {org!r} are handled on its management device. Use that device.",
        )
    return table


def _live_authority_key(service: Any, plan: RequestPolicyPlan) -> str:
    table = _require_live_mailbox_authority(service, plan.org, plan.tailnet_id)
    return _authority_key(table, plan.tailnet_id)


def prepare_request_policy_set(service: Any, org: str, accept: bool | None) -> RequestPolicyPlan:
    """Validate local ACL/lifecycle inside an actor turn with zero sidecar or store I/O."""

    from ..create.sub_org import effective_tailnet_id
    from ..lifecycle.binding import refuse_deleted_or_unbound
    from ..service import OrgNetworkError

    validate_org_name(org)
    if accept is not None and type(accept) is not bool:
        raise ValueError("accept must be a boolean or None")
    service._require_allows(org=org, action=ACTION_INVITE, resource=RESOURCE_ORG_MEMBERS)
    space = service._require_space(org)
    service._require_acl_space(org)
    refuse_deleted_or_unbound(service, org, space.space_id)
    state = service._org_state(org)
    if state in {"creating", "partial"}:
        raise OrgNetworkError("ORG_ACTION_NOT_AUTHORIZED", f"org {org!r} is {state}")
    tailnet_id = effective_tailnet_id(service._fs, service._home, org, space_id=space.space_id)
    public_ref = read_request_mailbox_ref(service._fs, space.space_id)
    if accept is not False:
        _require_ports(service)
        return RequestPolicyPlan(
            org=org,
            space_id=space.space_id,
            tailnet_id=tailnet_id,
            org_state=state,
            accept=accept,
            issuer=public_ref[0] if public_ref is not None else None,
            mailbox_id=public_ref[1] if public_ref is not None else None,
            action="enable" if accept is True else "ensure",
        )
    return RequestPolicyPlan(
        org=org,
        space_id=space.space_id,
        tailnet_id=tailnet_id,
        org_state=state,
        accept=False,
        issuer=public_ref[0] if public_ref is not None else None,
        mailbox_id=public_ref[1] if public_ref is not None else None,
        action="disable",
    )


def mailbox_failure(log: Callable[..., None], operation: str, error: Exception) -> OrgNetworkError:
    """Turn a failed mailbox step into its declared error and record the cause without its text."""
    from ..service import OrgNetworkError

    if isinstance(error, MailboxNotLoggedIn):
        return OrgNetworkError(ipc_errors.IDENTITY_UNBOUND, "sign in again to the mailbox deployment")
    if isinstance(error, MailboxPrincipalMismatch):
        return OrgNetworkError(ipc_errors.IDENTITY_CONFLICT, "the home identity changed")
    phase, reason = mailbox_failure_cause(error)
    unexpected = {"errorClass": type(error).__name__} if phase == "daemon" else {}
    log("warn", "org", "org.mailbox.failed", operation=operation, phase=phase, reason=reason, **unexpected)
    if busy := login_busy_text(error):
        text = busy
    elif phase in ("local-state", "daemon"):
        text = f"This device could not process the request mailbox ({phase}: {reason}). Retry or run 'mobe doctor'."
    else:
        text = f"The invitation and request service is unavailable ({phase}: {reason}). Try again later."
    return OrgNetworkError(ipc_errors.SERVICE_UNAVAILABLE, text, {"phase": phase, "reason": reason})


def _creation_throttled(retry_after_ms: int) -> OrgNetworkError:
    from ..service import OrgNetworkError

    return OrgNetworkError(
        ipc_errors.RATE_LIMITED, "Mailbox creation rate limited. Try again later.",
        {"retryAfterMs": max(1000, retry_after_ms)},
    )


def _mailbox_is_open(ports: RequestMailboxPorts, mailbox_id: str) -> bool:
    """Ask the issuer before reusing a saved mailbox; an unanswered question raises."""

    try:
        ports.mailbox.list_requests(mailbox_id, limit=1, timeout=_PROBE_SECONDS)
    except MailboxCapabilityMissing as error:
        if error.detail != "capability-missing":
            raise
        return False
    except MailboxError as error:
        if not mailbox_is_gone(error):
            raise
        return False
    return True


def obtain_mailbox(service: Any, ports: RequestMailboxPorts, local_id: str, issuer: str) -> str | None:
    """The saved mailbox if the issuer still has it open; a closed one is left for ``replace_mailbox``."""

    found = _lookup_recovered(ports, local_id, issuer)
    try:
        if found is None or releasing(service._home, found) or not _mailbox_is_open(ports, found):
            return None
    except MailboxRateLimited as error:
        raise _creation_throttled(error.retry_after_ms or 5000) from None
    return found


def replace_mailbox(service: Any, ports: RequestMailboxPorts, local_id: str) -> MailboxCreated:
    """Create a mailbox, then forget the closed one it replaces.

    The old record is dropped only after a successful create, so a refused
    create leaves the mailbox recognisably closed for the next attempt.
    """

    stale = ports.mailbox.lookup_mailbox_for_org(local_id)
    created = create_request_mailbox(service, ports, local_id)
    if stale is not None and stale.mailbox_id != created.mailbox_id and not releasing(service._home, stale.mailbox_id):
        forget_closed_mailbox(service._home, ports, local_id.removeprefix(INVITE_PREFIX), stale.mailbox_id)
    return created


def create_request_mailbox(service: Any, ports: RequestMailboxPorts, local_id: str) -> MailboxCreated:
    """Create a mailbox, releasing an idle one first when the account has none left."""
    from ..service import OrgNetworkError

    try:
        try:
            return ports.mailbox.create_mailbox(local_id)
        except MailboxCapacityReached:
            now_ms = int(service._now().timestamp() * 1000)
            if not reclaim_one(service._home, ports, service._log, now_ms):
                raise
            return ports.mailbox.create_mailbox(local_id)
    except MailboxCapacityReached:
        raise OrgNetworkError(
            ipc_errors.ORG_MAILBOX_LIMIT_REACHED,
            "Account limit reached for open invitation and request mailboxes. "
            "Delete unused organizations or wait for idle invitation mailboxes to expire before retrying.",
        ) from None
    except MailboxCreationThrottled as error:
        raise _creation_throttled(error.retry_after_ms) from None


def execute_mailbox_create(service: Any, plan: RequestPolicyPlan) -> tuple[str, str]:
    """Check live authority, recover or create mailbox, and record binding outside actor turns."""

    from ..service import OrgNetworkError

    if plan.accept is False:
        raise OrgNetworkError("AUTHORITY_UNREACHABLE", "unexpected mailbox create transition")
    ports = _require_ports(service)
    _require_live_mailbox_authority(service, plan.org, plan.tailnet_id)
    issuer = _resolve_deployed_issuer(service, ports)
    now_ms = int(time.time() * 1000)
    published = read_request_mailbox_ref(service._fs, plan.space_id)

    def replaces(mailbox_id: str) -> str | None:
        return None if published is None or published[1] == mailbox_id else published[1]

    try:
        recovered_id = obtain_mailbox(service, ports, plan.space_id, issuer)
        if recovered_id is not None:
            with mailbox_space_lock(service._home, plan.space_id):
                write_private_mailbox(
                    service._home,
                    org=plan.org,
                    space_id=plan.space_id,
                    issuer=issuer,
                    mailbox_id=recovered_id,
                    state="active",
                    now_ms=now_ms,
                    replaces=replaces(recovered_id),
                )
            return issuer, recovered_id
        with mailbox_space_lock(service._home, plan.space_id):
            private = read_private_mailbox(service._home, plan.space_id)
        if (
            private is not None
            and private["state"] == "active"
            and private["issuer"] == issuer
            and _mailbox_is_open(ports, private["mailboxId"])
        ):
            return issuer, private["mailboxId"]
        created = replace_mailbox(service, ports, plan.space_id)
        created_issuer = validate_issuer(created.issuer)
        mailbox_id = validate_mailbox_id(created.mailbox_id)
        if created_issuer != issuer:
            raise OrgNetworkError(ipc_errors.IDENTITY_CONFLICT, "mailbox creation returned unexpected issuer")
        with mailbox_space_lock(service._home, plan.space_id):
            write_private_mailbox(
                service._home,
                org=plan.org,
                space_id=plan.space_id,
                issuer=created_issuer,
                mailbox_id=mailbox_id,
                state="active",
                now_ms=now_ms,
                replaces=replaces(mailbox_id),
            )
        return created_issuer, mailbox_id
    except OrgNetworkError:
        raise
    except Exception as error:  # noqa: BLE001
        raise mailbox_failure(service._log, "open-requests", error) from None


def commit_request_policy_set(
    service: Any,
    org: str,
    accept: bool | None,
    *,
    issuer: str | None = None,
    mailbox_id: str | None = None,
) -> dict[str, Any]:
    """Commit public policy into ``directory/org.json`` inside an actor turn (local-only)."""

    from ..lifecycle.binding import refuse_deleted_or_unbound
    from ..service import OrgNetworkError

    validate_org_name(org)
    if accept is not None and type(accept) is not bool:
        raise ValueError("accept must be a boolean or None")
    service._require_allows(org=org, action=ACTION_INVITE, resource=RESOURCE_ORG_MEMBERS)
    space = service._require_space(org)
    service._require_acl_space(org)
    refuse_deleted_or_unbound(service, org, space.space_id)
    state = service._org_state(org)
    if state in {"creating", "partial"}:
        raise OrgNetworkError("ORG_ACTION_NOT_AUTHORIZED", f"org {org!r} is {state}")
    patch: dict[str, Any] = {}
    if accept is not None:
        patch["acceptRequests"] = accept
    if accept is not False:
        if issuer is None or mailbox_id is None:
            raise OrgNetworkError("AUTHORITY_UNREACHABLE", "missing mailbox metadata for enabled policy")
        patch["requestMailbox"] = {
            "issuer": validate_issuer(issuer),
            "mailboxId": validate_mailbox_id(mailbox_id),
        }
    if state == "legacy-active":
        patch["state"] = "active"
    service._store.put_org_meta(org, patch)
    effective_accept = read_accept_requests(service._fs, space.space_id) if accept is None else accept
    service._log("info", "org", "org.request_policy.set", org=org, spaceId=space.space_id, accept=effective_accept)
    return {"org": org, "accept": effective_accept}


def notify_request_policy_enabled(service: Any, org: str, space_id: str) -> None:
    """Notify the background mailbox worker outside actor turns after enable commit."""

    published = read_request_mailbox_ref(service._fs, space_id)
    if published is not None:
        try:
            forget_replaced_mailbox(service._home, space_id, published[1])
        except MailboxStoreError:
            service._log("warn", "org", "org.mailbox.settle_failed", spaceId=space_id)
    notify = getattr(service, "_on_request_policy_changed", None)
    if callable(notify):
        notify(org, space_id, True)


def set_request_policy(service: Any, org: str, accept: bool) -> dict[str, Any]:
    """Full serialized policy transition for direct non-actor callers."""

    validate_org_name(org)
    if type(accept) is not bool:
        raise ValueError("accept must be a boolean")
    with policy_operation_lock(Path(service._home), org):
        plan = prepare_request_policy_set(service, org, accept)
        if accept:
            issuer, mailbox_id = execute_mailbox_create(service, plan)
            result = commit_request_policy_set(service, org, True, issuer=issuer, mailbox_id=mailbox_id)
            notify_request_policy_enabled(service, org, plan.space_id)
            return result
        _require_authority_device(service, plan.org, plan.space_id)
        return commit_request_policy_set(service, org, False)


__all__ = [
    "RequestPolicyPlan",
    "authority_server_public",
    "commit_request_policy_set",
    "execute_mailbox_create",
    "notify_request_policy_enabled",
    "org_accept_requests",
    "org_address",
    "org_mailbox_locator",
    "org_request_mailbox_open",
    "policy_operation_lock",
    "prepare_request_policy_set",
    "read_accept_requests",
    "require_waiting_address",
    "read_request_mailbox_ref",
    "set_request_policy",
]
