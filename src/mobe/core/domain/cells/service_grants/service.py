# Decision notes (service grant documents, 2026-11-26):
# - Credential sealing reads the value only through identity's public
#   read_user_provider_value, so record decoding, route consistency, privacy
#   checks and field selection are identity's rules (grant documents fix). Without
#   fieldName an unconfigured entry yields its whole file text and a configured
#   record is refused as field-required. Plaintext bytes never enter logs,
#   events, return payloads, or exception messages.
# - No new error codes are introduced; every refusal uses existing frozen codes
#   in mobe.kernel.ipc_errors.
# - Grant documents fix (2026-11-26): a grant is refused unless
#   this device has a row under the caller in that org's directory; identifiers
#   are validated before any secret is read. A specific recipient must have
#   both a directory device row and current membership before creation or
#   renewal. Revocation never depends on parsing the old document: an
#   unreadable own document is replaced by a revoked tombstone that keeps
#   whatever fields still validate.
# - Integration fix (2026-11-27): at most one effective grant exists per
#   (local device, port, recipient), and a grant that finds it rewrites it in
#   place. Omitted credential and note retain the current values under the
#   same writer as revocation. Explicit null clears the field. The recipient
#   keeps the same Key entry and service entry, and its own edits to them. A
#   new grantId is issued only when no effective grant exists (never granted,
#   revoked or expired). Should a race have left several effective grants for
#   one target, the earliest is updated and the others are revoked. The reply
#   is {grant, updated}; a first grant emits service.grant.created and an
#   update service.grant.updated, with the same fields.
# - Every grant and revoke also deletes the caller's own documents in that
#   org that died (were revoked, or expired) more than CLEANUP_AFTER_MS ago,
#   so a grantor's directory stays within what recipients read
#   (MAX_GRANTOR_GRANT_DOCUMENTS). A document that cannot be parsed is not
#   touched. A failed deletion never fails the write: it is one
#   service.grant.cleanup_failed event; what was deleted is one
#   service.grant.cleaned event.
# - A new grantId is refused while the caller holds GRANT_DOCUMENT_CAP
#   documents in the org after that cleanup; an update in place is never
#   refused. No frozen error code names a quota, so the refusal is
#   SERVICE_UNAVAILABLE, already declared for service.grant, with a message
#   that says why and what to do.
# - A credential without a name is refused (INVALID_ARGUMENT): the recipient
#   derives a service entry only from a named grant, so the Key would arrive
#   with nothing to use it through. Without a credential a name stays
#   optional: such a grant only admits the device.
# - service.grants applies the recipient's scan bounds to all grantors,
#   including the same account sharing from another device (#1266):
#   a grantor over a limit is left out of "received" and named in
#   limitedGrantors (grantor null when the whole org stopped), so the listing
#   never answers "no grant" for what the daemon could not read either. The
#   caller's own grants are listed whole. documentCount gives each org's
#   document count under the caller, beside documentLimit, the per-grantor
#   bound recipients read by. Without org, an org whose grants cannot be read
#   is left out of every other key and named in unreadableOrgs, so it is
#   never reported as "no grant"; asked for that one org, the request refuses.
# - Received status (2026-11-27): the four added received-row fields are read
#   from the existing Key ledger and an existing manager's snapshot/bindings.
#   No listing starts service-connect. Without a manager, connected is false
#   and serviceName is null because no new derivation is done for display.
# - Exposure kind (D4 slice 2; owner decision relayed by t1rd, 2026-12-07):
#   service.grant looks its port up through lookup_exposure before the org
#   directory is read. No record is SERVICE_NOT_REGISTERED, as before, and so
#   is a kind the grant documents do not know. A model-gateway exposure is
#   granted like any other: the grant is the authorization, Magpie keys are
#   not, and the kind is copied into service.kind. An effective grant is
#   rewritten in place only by a grant of the same kind; under another kind
#   the same recipient gets a new document, because a grant admits only to an
#   exposure of its own kind.
# - revoke_all_for_port reports each grant it could not revoke with its org,
#   grantId and code, and carries on with the next one; an org whose grants
#   could not be listed is reported with grantId null. The unexpose that
#   calls it returns that list instead of swallowing it (t1rd 2026-12-07).
# - Implicit cleanup started by a create or renewal re-checks the bound
#   grantor before every document it deletes. If the binding is lost part
#   way through, that request is refused, but the documents already deleted
#   are still reported in the one service.grant.cleaned event before the
#   refusal leaves (UC12 review of #328, 2026-12-08): a deletion must never
#   happen without its event.
# - Each daemon shares one bounded writer across per-request services. Exposure
#   and device lookups precede it. Select the current grant only after entry,
#   and release before IPC schedules admission. Listings and the separate
#   unexpose policy do not acquire this writer.
"""Service-grant domain service: ``service.grant``, ``service.revoke``, ``service.grants``."""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import time
from _thread import LockType
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from enum import Enum, auto
from pathlib import Path
from threading import Lock
from typing import Any

from mobe.core.runtime.agent.desired_state import ServiceGrantOrigin
from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.identity import (
    SealedEnvelope,
    SecretResolutionError,
    org_space_name,
    read_user_provider_value,
)
from mobe.kernel import EXPOSURE_KINDS, MODEL_GATEWAY_KIND, DaemonRequestError, canonical_user_uri, ipc_errors

from .consumer.keys import stored_key
from .models import (
    ALL_MEMBERS,
    ExposureRef,
    GRANT_PROTOCOLS,
    SCHEMA_VERSION,
    GrantRecipient,
    ServiceEndpoint,
    ServiceGrant,
    StoredServiceGrant,
    generate_grant_id,
    grant_view,
    normalize_bare_owner,
    parse_device_target,
    received_grant_view,
    validate_grant_id,
)
from .queries import (
    MAX_GRANTOR_GRANT_DOCUMENTS,
    GrantScanLimited,
    ScanLimits,
    effective_grants_for_recipient,
    is_grant_effective,
    load_org_service_grants,
    recipient_matches,
    scan_org_service_grants,
)

GRANT_DOCUMENT_CAP = 240
CLEANUP_AFTER_MS = 7 * 24 * 60 * 60 * 1000
CREATED_EVENT = "service.grant.created"
UPDATED_EVENT = "service.grant.updated"
CLEANED_EVENT = "service.grant.cleaned"
CLEANUP_FAILED_EVENT = "service.grant.cleanup_failed"
_CREDENTIAL_KEYS = frozenset({"entryId", "fieldName"})
_UNPARSEABLE = (ValueError, TypeError, KeyError, RecursionError)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _translate_orgfs_error(
    error: OrgFsError, *, context: str, allow_unknown: bool = False
) -> DaemonRequestError:
    if error.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN and allow_unknown:
        return ipc_errors.SubmitOutcomeUnknownError(
            "the write may or may not be saved; read the service grant before writing again",
            {"commitState": str(error.details.get("commitState") or "unknown")},
        )
    if error.code in {"not-a-member", "not-owner", "protected-path"}:
        return DaemonRequestError(
            ipc_errors.SERVICE_NOT_AUTHORIZED,
            f"not authorized to {context} in org directory",
        )
    if error.code == "unknown-space":
        return DaemonRequestError(
            ipc_errors.SERVICE_NOT_REGISTERED,
            "org directory space is not available",
        )
    if error.code == "unknown-doc":
        return DaemonRequestError(
            ipc_errors.SERVICE_UNAVAILABLE,
            "org service-grants directory is not initialized yet; it is created the next time "
            "the org owner's upgraded daemon publishes its device row",
        )
    return DaemonRequestError(
        ipc_errors.SERVICE_UNAVAILABLE,
        f"org directory unavailable while attempting to {context}",
    )


@contextmanager
def _after_grant_write() -> Iterator[None]:
    try:
        yield
    except Exception as error:
        raise ipc_errors.SubmitOutcomeUnknownError(
            "the service grant was saved; read the grant state before writing again",
            {"commitState": "saved"},
        ) from error


def _parse_credential_ref(credential: object) -> tuple[str, str | None]:
    if not isinstance(credential, Mapping):
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT, "credential must be an object"
        )
    unknown = set(credential) - _CREDENTIAL_KEYS
    if unknown or "entryId" not in credential:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            "credential must contain entryId and optional fieldName only",
        )
    entry_id = credential.get("entryId")
    field_name = credential.get("fieldName")
    if type(entry_id) is not str or (field_name is not None and type(field_name) is not str):
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT, "credential.entryId and credential.fieldName must be strings"
        )
    return entry_id, field_name


def _read_secret(home: Path, entry_id: str, field_name: str | None) -> bytes:
    try:
        value = read_user_provider_value(home, entry_id, field_name)
    except SecretResolutionError as error:
        raise DaemonRequestError(error.code, str(error)) from None
    except ValueError:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT, "credential.entryId or credential.fieldName is invalid"
        ) from None
    try:
        return value.encode("utf-8")
    except UnicodeEncodeError:
        raise DaemonRequestError(
            ipc_errors.AGENT_SECRET_RESOLUTION_FAILED,
            f"secret resolution invalid: entry={entry_id!r} phase='encode'",
        ) from None


def _died_at(grant: ServiceGrant) -> int | None:
    ends = [value for value in (grant.revoked_at_ms, grant.expires_at_ms) if value is not None]
    return min(ends) if ends else None


def _row_owner(row: Any) -> str | None:
    try:
        return normalize_bare_owner(row.owner)
    except ValueError:
        return None


class _Missing(Enum):
    OMITTED = auto()


_WRITER_TIMEOUT_SECONDS = 2.0


class ServiceGrantService:
    """Owner-authored service grant lifecycle and readonly listing."""

    def __init__(
        self,
        *,
        store: OrgFsDirectoryStore,
        home: Path,
        owner: str,
        local_device_id: str,
        lookup_exposure: Callable[[int], ExposureRef | None],
        writer: LockType | None = None,
        bound_grantor: Callable[[str], tuple[str, str, int] | None] | None = None,
        now_ms: Callable[[], int] | None = None,
        logger: Callable[..., None] | None = None,
        status: Callable[[], Mapping[ServiceGrantOrigin, Mapping[str, Any]]] | None = None,
    ) -> None:
        self._writer = writer if writer is not None else Lock()
        self._store = store
        self._home = Path(home)
        self._owner = normalize_bare_owner(owner)
        self._bound_grantor = bound_grantor
        if not isinstance(local_device_id, str) or not local_device_id:
            raise ValueError("local_device_id must be a non-empty string")
        self._local_device_id = local_device_id
        self._lookup_exposure = lookup_exposure
        self._now_ms = now_ms or _now_ms
        self._logger = logger
        self._status = status

    @contextmanager
    def _writing(self) -> Iterator[None]:
        if not self._writer.acquire(timeout=_WRITER_TIMEOUT_SECONDS):
            raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "service grant writer is busy")
        try:
            yield
        finally:
            self._writer.release()

    def _require_bound_grantor(self, expected: tuple[str, str, int] | None = None) -> tuple[str, str, int]:
        current = self._bound_grantor(self._owner) if self._bound_grantor is not None else None
        if current is None or (expected is not None and current != expected):
            raise DaemonRequestError(ipc_errors.SERVICE_NOT_AUTHORIZED, "grantor has no matching login binding")
        return current

    def _received_view(
        self, item: StoredServiceGrant, now: int, statuses: Mapping[ServiceGrantOrigin, Mapping[str, Any]]
    ) -> dict[str, Any]:
        origin = ServiceGrantOrigin(item.org, item.grantor, item.grant.grant_id)
        endpoint = item.grant.service
        gateway = endpoint is not None and endpoint.kind == MODEL_GATEWAY_KIND
        entry_id = None if gateway else stored_key(self._home, origin)
        status = statuses.get(origin, {})
        service_name = status.get("serviceName")
        return received_grant_view(
            item,
            now_ms=now,
            effective=is_grant_effective(item.grant, now_ms=now),
            key_stored=entry_id is not None,
            entry_id=entry_id,
            connected=status.get("connected") is True,
            service_name=service_name if isinstance(service_name, str) else None,
        )

    def grant(
        self,
        *,
        org: str,
        port: int,
        device: str,
        expires_at_ms: int | None = None,
        name: str | None | _Missing = _Missing.OMITTED,
        protocol: str | None = None,
        note: str | None | _Missing = _Missing.OMITTED,
        credential: Mapping[str, Any] | None | _Missing = _Missing.OMITTED,
        confirmed_by: str | None = None,
    ) -> dict[str, Any]:
        """Authorize one recipient device or ``@members`` to reach an exposed local port."""

        now = self._now_ms()
        try:
            org_space_name(org)
            if type(port) is not int or not (1 <= port <= 65535):
                raise ValueError("port must be an integer in 1..65535")
            recipient = parse_device_target(device)
            resolved_protocol = "tcp" if protocol is None else protocol
            if resolved_protocol not in GRANT_PROTOCOLS:
                raise ValueError("protocol must be 'tcp' or 'http'")
            if expires_at_ms is not None:
                if type(expires_at_ms) is not int or expires_at_ms <= now:
                    raise ValueError("expiresAtMs must be an integer in the future")
            endpoint = ServiceEndpoint(
                device_id=self._local_device_id,
                port=port,
                name=None if name is _Missing.OMITTED else name,
                protocol=resolved_protocol,
                note=None if note is _Missing.OMITTED else note,
            )
        except ValueError as error:
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from None

        cred_ref: tuple[str, str | None] | None = None
        if credential is not _Missing.OMITTED and credential is not None:
            if recipient == ALL_MEMBERS:
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    "service grant for @members cannot include a credential",
                )
            cred_ref = _parse_credential_ref(credential)

        exposure = self._lookup_exposure(port)
        if exposure is None:
            raise DaemonRequestError(
                ipc_errors.SERVICE_NOT_REGISTERED,
                f"port {port} is not currently exposed on this device",
            )
        if exposure.kind is not None and exposure.kind not in EXPOSURE_KINDS:
            raise DaemonRequestError(
                ipc_errors.SERVICE_NOT_REGISTERED,
                f"port {port} is exposed as a kind of service that grants do not know",
            )
        endpoint = dataclasses.replace(endpoint, kind=exposure.kind)

        try:
            devices = self._store.list_devices(org)
        except OrgFsError as error:
            raise _translate_orgfs_error(error, context="read org directory") from None
        if not any(
            row.device_id == self._local_device_id and _row_owner(row) == self._owner
            for row in devices
        ):
            raise DaemonRequestError(
                ipc_errors.SERVICE_DEVICE_UNAVAILABLE,
                "this device has not published its row under the caller in that org directory",
            )

        recipient_public_bytes: bytes | None = None
        if isinstance(recipient, GrantRecipient):
            target_row = next(
                (
                    row
                    for row in devices
                    if row.device_id == recipient.device_id
                    and _row_owner(row) == recipient.owner
                ),
                None,
            )
            if target_row is None:
                raise DaemonRequestError(
                    ipc_errors.SERVICE_DEVICE_UNAVAILABLE,
                    "recipient device is not registered under that owner in the org directory",
                )
            try:
                recipient_is_member = self._store.is_member(org, recipient.owner)
            except OrgFsError as error:
                raise _translate_orgfs_error(error, context="check recipient membership") from None
            if not recipient_is_member:
                raise DaemonRequestError(
                    ipc_errors.SERVICE_NOT_AUTHORIZED,
                    "recipient owner is not a current member of that org",
                )
            if cred_ref is not None:
                if (
                    target_row.encryption_key_id is None
                    or target_row.encryption_public_key is None
                ):
                    raise DaemonRequestError(
                        ipc_errors.SERVICE_DEVICE_UNAVAILABLE,
                        "recipient device has not published an encryption public key",
                    )
                try:
                    recipient_public_bytes = base64.b64decode(
                        target_row.encryption_public_key, validate=True
                    )
                except ValueError:
                    raise DaemonRequestError(
                        ipc_errors.SERVICE_DEVICE_UNAVAILABLE,
                        "recipient device encryption public key is invalid",
                    ) from None

        grantor = self._require_bound_grantor()
        with self._writing():
            self._require_bound_grantor(grantor)
            now = self._now_ms()
            if expires_at_ms is not None and expires_at_ms <= now:
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "expiresAtMs must be an integer in the future")
            if confirmed_by is not None and confirmed_by != canonical_user_uri(self._owner):
                raise DaemonRequestError(ipc_errors.SERVICE_NOT_AUTHORIZED, "grantor identity mismatch")
            current = self._current(
                org, port=port, kind=endpoint.kind, recipient=recipient, now=now, grantor=grantor,
            )
            sealed_credential = None
            if current is not None and current.service is not None:
                if credential is _Missing.OMITTED:
                    sealed_credential = current.credential
                if note is _Missing.OMITTED:
                    endpoint = dataclasses.replace(endpoint, note=current.service.note)
                if name is _Missing.OMITTED and (sealed_credential is not None or cred_ref is not None):
                    endpoint = dataclasses.replace(endpoint, name=current.service.name)
            if endpoint.name is None and (sealed_credential is not None or cred_ref is not None):
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    "a service grant with a credential needs a name for the recipient's service entry",
                )
            self._clean(org, now, grantor=grantor)
            if current is None:
                self._check_room(org)
                grant_id = generate_grant_id()
                granted_at_ms: int | None = now
                updated_at_ms: int | None = None
            else:
                grant_id = current.grant_id
                granted_at_ms = current.granted_at_ms
                updated_at_ms = now

            if cred_ref is not None:
                assert isinstance(recipient, GrantRecipient)
                assert recipient_public_bytes is not None
                entry_id, field_name = cred_ref
                self._require_bound_grantor(grantor)
                secret_bytes = _read_secret(self._home, entry_id, field_name)
                try:
                    sealed_credential = SealedEnvelope.seal_service_grant(
                        secret_bytes,
                        org=org,
                        grant_id=grant_id,
                        grantor=self._owner,
                        service_device=self._local_device_id,
                        port=port,
                        recipient_owner=recipient.owner,
                        recipient_device=recipient.device_id,
                        recipient_public_key=recipient_public_bytes,
                    )
                except SealedEnvelope.ServiceGrantError as error:
                    raise DaemonRequestError(error.code, str(error)) from None

            grant = ServiceGrant(
                schema_version=SCHEMA_VERSION,
                grant_id=grant_id,
                service=endpoint,
                recipient=recipient,
                granted_at_ms=granted_at_ms,
                expires_at_ms=expires_at_ms,
                revoked_at_ms=None,
                credential=sealed_credential,
                updated_at_ms=updated_at_ms,
            )
            self._require_bound_grantor(grantor)
            try:
                self._store.put_service_grant(org, self._owner, grant_id, grant.as_record())
            except OrgFsError as error:
                raise _translate_orgfs_error(
                    error, context="write service grant", allow_unknown=True
                ) from None

        with _after_grant_write():
            stored = StoredServiceGrant(org=org, grantor=self._owner, grant=grant)
            self._emit(
                "info",
                CREATED_EVENT if current is None else UPDATED_EVENT,
                org=org,
                grantId=grant_id,
                grantor=self._owner,
                serviceDeviceId=self._local_device_id,
                port=port,
                recipient=(
                    ALL_MEMBERS
                    if isinstance(recipient, str)
                    else f"{recipient.owner}/{recipient.device_id}"
                ),
                hasCredential=sealed_credential is not None,
                expiresAtMs=expires_at_ms,
            )
            return {
                "grant": grant_view(stored, now_ms=now, effective=is_grant_effective(grant, now_ms=now)),
                "updated": current is not None,
            }

    def _current(
        self, org: str, *, port: int, kind: str | None, recipient: GrantRecipient | str, now: int, grantor: tuple[str, str, int],
    ) -> ServiceGrant | None:
        """The effective grant to rewrite for this target; extra ones a race left are revoked."""

        matches = sorted(
            (
                item.grant
                for item in self._own_effective(org, port=port, now=now)
                if item.grant.recipient == recipient
                and item.grant.service is not None
                and item.grant.service.kind == kind
            ),
            key=lambda grant: (grant.granted_at_ms or 0, grant.grant_id),
        )
        for extra in matches[1:]:
            self._revoke(org, extra.grant_id, grantor=grantor)
        return matches[0] if matches else None

    def _check_room(self, org: str) -> None:
        try:
            count = len(self._store.service_grant_ids(org, self._owner))
        except OrgFsError as error:
            raise _translate_orgfs_error(error, context="count service grants") from None
        if count >= GRANT_DOCUMENT_CAP:
            raise DaemonRequestError(
                ipc_errors.SERVICE_UNAVAILABLE,
                f"service grant document limit reached in org {org}: {count} of "
                f"{GRANT_DOCUMENT_CAP} documents hold no room for a new grant "
                f"(recipients read at most {MAX_GRANTOR_GRANT_DOCUMENTS} per grantor); "
                "renewing an existing grant still works; "
                "revoke grants you no longer use; they are deleted 7 days later",
            )

    def _clean_after_revoke(self, org: str) -> None:
        """The revocation is saved, so no cleanup failure may replace its answer."""

        try:
            self._clean(org, self._now_ms())
        except Exception as error:  # noqa: BLE001 - cleanup never changes the write answer
            with contextlib.suppress(Exception):
                self._cleanup_failed(org, None, error)

    def _clean(self, org: str, now: int, *, grantor: tuple[str, str, int] | None = None) -> None:
        """Delete long-dead documents; an implicit cleanup must still match the initiating grantor."""

        try:
            loaded = load_org_service_grants(self._store, org, owner=self._owner)
        except Exception as error:  # noqa: BLE001 - cleanup never fails the write
            self._cleanup_failed(org, None, error)
            return
        removed: list[str] = []
        refusal: DaemonRequestError | None = None
        for item in loaded:
            died_at = _died_at(item.grant)
            if died_at is None or now - died_at <= CLEANUP_AFTER_MS:
                continue
            if grantor is not None:
                try:
                    self._require_bound_grantor(grantor)
                except DaemonRequestError as error:
                    refusal = error
                    break
            try:
                if self._store.remove_service_grant(org, self._owner, item.grant.grant_id):
                    removed.append(item.grant.grant_id)
            except Exception as error:  # noqa: BLE001 - cleanup never fails the write
                self._cleanup_failed(org, item.grant.grant_id, error)
        if removed:
            self._emit("info", CLEANED_EVENT, org=org, grantor=self._owner, grantIds=removed)
        if refusal is not None:
            raise refusal

    def _cleanup_failed(self, org: str, grant_id: str | None, error: Exception) -> None:
        code = getattr(error, "code", None)
        self._emit(
            "warn",
            CLEANUP_FAILED_EVENT,
            org=org,
            grantor=self._owner,
            grantId=grant_id,
            errorCode=code if isinstance(code, str) else type(error).__name__,
        )

    def revoke(self, *, org: str, grant_id: str) -> dict[str, Any]:
        """Revoke one of the caller's grants by setting ``revokedAtMs`` and clearing ``credential``.

        Revocation does not depend on parsing the stored document. When the
        caller's own document exists but cannot be read or validated, a
        minimal revoked tombstone replaces it, keeping each field that still
        validates; the reader lists it as revoked. An absent document returns
        ``revoked: false``; a write failure is a request error. Either way the
        caller's long-dead documents in ``org`` are then cleaned up.
        """

        try:
            org_space_name(org)
            validate_grant_id(grant_id)
        except ValueError as error:
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from None
        with self._writing():
            result = self._revoke(org, grant_id)
            self._clean_after_revoke(org)
            return result

    def _revoke(self, org: str, grant_id: str, *, grantor: tuple[str, str, int] | None = None) -> dict[str, Any]:
        try:
            raw_doc = self._store.read_service_grant(org, self._owner, grant_id)
            exists = raw_doc is not None or self._store.service_grant_exists(
                org, self._owner, grant_id
            )
        except OrgFsError as error:
            raise _translate_orgfs_error(error, context="read service grant") from None

        if not exists:
            try:
                others = self._store.list_service_grants(org)
            except OrgFsError as error:
                raise _translate_orgfs_error(error, context="list service grants") from None
            if any(
                owner != self._owner and gid == grant_id
                for owner, gid, _record in others
            ):
                raise DaemonRequestError(
                    ipc_errors.SERVICE_NOT_AUTHORIZED,
                    "cannot revoke a service grant owned by another member",
                )
            return {"grantId": grant_id, "revoked": False}

        existing: ServiceGrant | None
        try:
            existing = None if raw_doc is None else ServiceGrant.from_record(raw_doc)
        except _UNPARSEABLE:
            existing = None
        if existing is not None and existing.grant_id != grant_id:
            existing = None
        if existing is not None and existing.revoked_at_ms is not None:
            return {"grantId": grant_id, "revoked": False}

        now = self._now_ms()
        revoked_grant = (
            ServiceGrant.tombstone(grant_id, raw_doc, revoked_at_ms=now)
            if existing is None
            else dataclasses.replace(existing, revoked_at_ms=now, credential=None)
        )
        if grantor is not None:
            self._require_bound_grantor(grantor)
        try:
            self._store.put_service_grant(
                org, self._owner, grant_id, revoked_grant.as_record()
            )
        except OrgFsError as error:
            raise _translate_orgfs_error(
                error, context="revoke service grant", allow_unknown=True
            ) from None

        with _after_grant_write():
            self._emit(
                "info",
                "service.grant.revoked",
                org=org,
                grantId=grant_id,
                grantor=self._owner,
                revokedAtMs=now,
                tombstone=existing is None,
            )
            return {"grantId": grant_id, "revoked": True}

    def revoke_all_for_port(self, port: int) -> dict[str, Any]:
        """Revoke every effective grant this device issued for ``port``, in every org.

        Meant for the path that stops exposing ``port`` (wired by a later
        slice). "Exposed" is the desired state in the exposure store, not
        whether a listener is up, so callers invoke this when the desired
        exposure is removed. Only grants authored by the caller whose
        ``service.deviceId`` is this device are touched. A failure in one org
        is reported in ``failed`` with its error code and does not stop the
        other orgs, and so is one grant that could not be revoked, with its
        ``grantId``; an org whose grants could not be listed has ``grantId``
        ``None``.
        """

        if type(port) is not int or not (1 <= port <= 65535):
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT, "port must be an integer in 1..65535"
            )
        grantor = self._require_bound_grantor()
        now = self._now_ms()
        try:
            orgs = self._store.orgs()
        except OrgFsError as error:
            raise _translate_orgfs_error(error, context="list orgs") from None
        revoked: list[dict[str, str]] = []
        failed: list[dict[str, str | None]] = []
        for org in orgs:
            try:
                effective = self._own_effective(org, port=port, now=now)
            except DaemonRequestError as error:
                failed.append({"org": org, "grantId": None, "code": error.code})
                effective = []
            for item in effective:
                grant_id = item.grant.grant_id
                try:
                    if self._revoke(org, grant_id, grantor=grantor)["revoked"]:
                        revoked.append({"org": org, "grantId": grant_id})
                except DaemonRequestError as error:
                    failed.append({"org": org, "grantId": grant_id, "code": error.code})
            try:
                self._clean(org, now, grantor=grantor)
            except DaemonRequestError as error:
                self._cleanup_failed(org, None, error)
        return {"port": port, "revoked": revoked, "failed": failed}

    def _own_effective(
        self, org: str, *, port: int, now: int
    ) -> list[StoredServiceGrant]:
        try:
            loaded = load_org_service_grants(self._store, org, owner=self._owner)
        except OrgFsError as error:
            raise _translate_orgfs_error(error, context="list service grants") from None
        return [
            item
            for item in loaded
            if is_grant_effective(item.grant, now_ms=now)
            and item.grant.service is not None
            and item.grant.service.device_id == self._local_device_id
            and item.grant.service.port == port
        ]

    def grants(
        self,
        *,
        org: str | None = None,
        port: int | None = None,
        include_revoked: bool = False,
    ) -> dict[str, Any]:
        """List caller-authored and caller-received grants without decrypting or connecting."""

        try:
            if org is not None:
                org_space_name(org)
            if port is not None and (type(port) is not int or not (1 <= port <= 65535)):
                raise ValueError("port must be an integer in 1..65535")
            if type(include_revoked) is not bool:
                raise ValueError("includeRevoked must be a boolean")
        except ValueError as error:
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from None

        now = self._now_ms()
        try:
            orgs = [org] if org is not None else self._store.orgs()
        except OrgFsError as error:
            raise _translate_orgfs_error(error, context="list orgs") from None
        granted_items: list[StoredServiceGrant] = []
        received_items: list[StoredServiceGrant] = []
        document_count: dict[str, int] = {}
        limited: list[dict[str, Any]] = []
        unreadable: list[str] = []

        for target_org in orgs:
            try:
                own_items, candidates, org_limited = self._read_org(target_org)
                document_count[target_org] = len(
                    self._store.service_grant_ids(target_org, self._owner)
                )
            except OrgFsError as error:
                if org is not None:
                    raise _translate_orgfs_error(
                        error, context="list service grants"
                    ) from None
                unreadable.append(target_org)
                continue
            limited.extend(org_limited)

            for item in own_items:
                if port is not None and (item.grant.service is None or item.grant.service.port != port):
                    continue
                if include_revoked or is_grant_effective(item.grant, now_ms=now):
                    granted_items.append(item)

            if include_revoked:
                matched_received = [
                    item
                    for item in candidates
                    if recipient_matches(
                        item.grant,
                        bare_owner=self._owner,
                        device_id=self._local_device_id,
                    )
                ]
            else:
                matched_received = list(
                    effective_grants_for_recipient(
                        candidates,
                        owner=self._owner,
                        device_id=self._local_device_id,
                        now_ms=now,
                    )
                )
            for item in matched_received:
                if port is not None and (item.grant.service is None or item.grant.service.port != port):
                    continue
                received_items.append(item)

        granted_items.sort(key=lambda item: (item.org, item.grantor, item.grant.grant_id))
        received_items.sort(key=lambda item: (item.org, item.grantor, item.grant.grant_id))
        statuses = {} if self._status is None else self._status()
        return {
            "granted": [
                grant_view(
                    item,
                    now_ms=now,
                    effective=is_grant_effective(item.grant, now_ms=now),
                )
                for item in granted_items
            ],
            "received": [
                self._received_view(item, now, statuses)
                for item in received_items
            ],
            "documentCount": document_count,
            "documentLimit": MAX_GRANTOR_GRANT_DOCUMENTS,
            "limitedGrantors": limited,
            "unreadableOrgs": sorted(unreadable),
        }

    def _read_org(
        self, org: str
    ) -> tuple[
        tuple[StoredServiceGrant, ...], list[StoredServiceGrant], list[dict[str, Any]]
    ]:
        """Read the whole account for management and bounded remote services for this device."""

        try:
            scan = scan_org_service_grants(self._store, org, ScanLimits(self._store.orgfs))
        except GrantScanLimited as stopped:
            own = load_org_service_grants(self._store, org, owner=self._owner)
            return own, [], [{"org": org, "grantor": None, "reason": stopped.reason}]
        if self._owner in scan.limited:
            own = load_org_service_grants(self._store, org, owner=self._owner)
        else:
            own = tuple(item for item in scan.grants if item.grantor == self._owner)
        candidates = [
            item
            for item in scan.grants
            if item.grantor != self._owner
            or (item.grant.service is not None and item.grant.service.device_id != self._local_device_id)
        ]
        limited = [
            {"org": org, "grantor": grantor, "reason": reason}
            for grantor, reason in sorted(scan.limited.items())
        ]
        return own, candidates, limited

    def _emit(self, level: str, event: str, **fields: Any) -> None:
        if self._logger is not None:
            self._logger(level, "service", event, **fields)


__all__ = ["ServiceGrantService"]
