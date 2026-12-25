# Decision record (W2A-LOGIN-INPROC, 2026-11-21):
# - Retired the isolated onboarding worker subprocess, socketpair frame protocol,
#   and pass_fds descriptor inheritance (which blocked Windows onboarding).
# - IdentityCredentialPort and its public types/error codes remain unchanged;
#   IdentityCredentialService now drives OIDC device authorization and commits
#   credentials in-process while verifying IdentityTransactionLock.is_held_in_process(home).
# - Credential and OIDC modules are lazy-imported inside methods to preserve the
#   T11 import boundary (importing mobe.identity or daemon onboarding never
#   loads mobe.core.domain.cells.kinds.user.onboarding.credentials).
# Decision record (org-join mint step 2, t1rd 2026-12-07):
# - mint_org_join_proof takes the home's IdentityTransactionLock itself; its
#   timeout bounds the lock wait and the issuer requests, and a busy lock
#   refuses with IssuerUnavailable before anything is sent.
# - No method hands out an access token: the refresh flight in
#   credentials/refresh.py is reached only through the org-join mint, and the
#   name refresh_access_token stays in the T11 resident scan so no such method
#   is rebuilt (the CLI refresh wrapper was deleted in step 5 L2, t1rd ruling
#   (B) 2026-12-08; the hosted invite short link was retired 2026-12-09).
# Decision record (logout revocation, t1rd and t257 rulings 2026-12-08):
# - revoke_refresh_token spends the stored refresh token on the issuer's RFC
#   7009 endpoint once, through credentials/refresh.py, under the home's
#   IdentityTransactionLock.  By default it takes the lock itself, waiting at
#   most ``timeout`` (which also bounds the issuer requests); it never skips the
#   acquire because is_held_in_process is true, since that answer is per
#   process and another thread (a serving relogin commit) may hold it.
# - lock_held=True is only for the bootstrap logout, which holds the lock from
#   admission on; the service then only verifies is_held_in_process.
# - Nothing is sent and the answer is ``skipped`` when the lock is busy, the
#   lock_held check fails or the home is missing.  The method never raises; an
#   unexpected failure is ``unreachable`` because a POST may have left.
# - ``with_access_token`` is the only access-token consumption path: it refreshes
#   once, gives the action a bearer JSON POST and a public JSON GET, and never
#   returns or logs the token.
# Decision record (logout revocation budget, owner ruling 2026-12-10):
# - The revocation's ``timeout`` is the same issuer deadline the login side
#   grants one issuer round trip (``_MINT_TIMEOUT_SECONDS``: the budget of
#   ``with_access_token`` and ``mint_org_join_proof``, which bounds the lock
#   wait and all the issuer requests together), not a constant of its own.
# - Why: a staging acceptance measured, from one machine through its egress
#   proxy, discovery at 1.66 s and the RFC 7009 POST at 2.26 s and 3.52 s.
#   Both requests share the deadline, so the former 3 s ran out on that path
#   and the acceptance's logout answered ``unreachable`` (the receipt keeps
#   no reason, so for that logout the cause is inferred); the refresh token
#   then stayed alive at the issuer until it expired (30 days).
# - Nothing else changes: the deadline still covers the lock wait and both
#   requests, ``skipped``/``refused``/``unreachable`` keep their meaning, and
#   logout still completes whatever the answer is.  A caller may pass a shorter
#   ``timeout``.
# Decision record (stop during a refresh, #2557, t1rd and t3bc 2026-12-24):
# - settle_login_refresh is for a stop that ends the process.  It hands over
#   to credentials/refresh.py, whose header has the rules, and touches neither
#   the credential nor the identity lock, which the running refresh holds.
"""In-process identity-credential service behind the public onboarding port."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, Literal, Mapping
from urllib.parse import urlsplit

from .ports import (
    AuthProfile,
    CommitPermit,
    HttpTransport,
    IdentityBegin,
    IdentityCredentialPort,
    IdentityError,
    IdentityPublicState,
    IdentityWorkerError,
)

_MINT_TIMEOUT_SECONDS = 30.0
_REVOKE_TIMEOUT_SECONDS = _MINT_TIMEOUT_SECONDS
_REVOKE_MIN_WAIT_SECONDS = 0.05

_OperationState = Literal["pending", "committed", "cancelled", "failed"]


@dataclass
class _Operation:
    operation_id: str
    profile: AuthProfile
    home: Path
    permit: CommitPermit
    client: Any
    endpoints: Any
    authorization: Any | None
    interval: float
    deadline: float
    state: _OperationState = "pending"
    owner: str | None = None
    issuer: str | None = None
    user_id: str | None = None
    receipt: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None

    def clear_secrets(self) -> None:
        self.authorization = None


class IdentityCredentialService(IdentityCredentialPort):
    """Serves one identity-credential operation in-process under the home lock."""

    def __init__(self, *, timeout: float = 60.0) -> None:
        self._timeout = timeout
        self._op: _Operation | None = None
        self._begin_used = False
        self._closed = False
        self._state_lock = threading.RLock()
        self._cancellation_epoch = 0

    def begin(
        self,
        *,
        profile: AuthProfile,
        home: Path,
        permit: CommitPermit | None,
        lock_fd: int | None = None,
        transport: HttpTransport | None = None,
    ) -> IdentityBegin:
        del lock_fd
        with self._state_lock:
            if self._closed:
                raise IdentityWorkerError("IDENTITY_WORKER_CLOSED", "service is closed")
            if self._begin_used or self._op is not None:
                raise IdentityWorkerError(
                    "IDENTITY_WORKER_BUSY", "one worker serves one identity operation"
                )
            self._begin_used = True

        try:
            if permit is None:
                raise IdentityWorkerError(
                    "PERMIT_REQUIRED",
                    "identity commit requires a narrow commit permit; nothing was written",
                )
            target_home = Path(home)
            if target_home.resolve() != Path(permit.home).resolve():
                raise IdentityWorkerError(
                    "PERMIT_HOME_MISMATCH",
                    "commit permit belongs to another home; nothing was written",
                )
            if not target_home.is_absolute() or not target_home.is_dir():
                raise IdentityWorkerError(
                    "HOME_UNAVAILABLE", "permit home is not an existing absolute directory"
                )
            if not isinstance(permit.expires_at, int) or isinstance(
                permit.expires_at, bool
            ):
                raise IdentityWorkerError(
                    "PERMIT_INVALID", "permit expiresAt must be an integer"
                )
            if not isinstance(permit.bootstrap, bool):
                raise IdentityWorkerError(
                    "PERMIT_INVALID", "permit bootstrap must be boolean"
                )
            from mobe.kernel import IdentityTransactionLock

            if not IdentityTransactionLock.is_held_in_process(target_home):
                raise IdentityWorkerError(
                    "IDENTITY_LOCK_REQUIRED",
                    "identity transaction lock is not held in-process for home",
                )
            from .credentials.flow import validate_begin_permit
            from .credentials.oidc import OidcClient, initial_interval

            validate_begin_permit(
                permit=permit,
                profile=profile,
                home=target_home,
                lock_home=target_home,
                now_epoch=int(time.time()),
            )
            client = OidcClient(
                transport if transport is not None else HttpTransport()
            )
            endpoints = client.fetch_endpoints(profile)
            authorization = client.request_device_authorization(endpoints, profile)
        except IdentityError as error:
            self.close()
            if isinstance(error, IdentityWorkerError):
                raise
            raise IdentityWorkerError(error.code, str(error), error.data) from error
        except BaseException:
            self.close()
            raise

        with self._state_lock:
            if self._closed:
                authorization = None
                raise IdentityWorkerError("IDENTITY_WORKER_CLOSED", "service is closed")
            self._op = _Operation(
                operation_id=permit.operation_id,
                profile=profile,
                home=target_home,
                permit=permit,
                client=client,
                endpoints=endpoints,
                authorization=authorization,
                interval=initial_interval(authorization),
                deadline=time.monotonic() + authorization.expires_in,
            )
        return IdentityBegin(
            operation_id=permit.operation_id,
            verification_uri=(
                authorization.verification_uri_complete
                or authorization.verification_uri
            ),
            user_code=authorization.user_code,
            expires_in=authorization.expires_in,
            interval=authorization.interval,
        )

    def poll_public(self, operation_id: str) -> IdentityPublicState:
        operation = self._require_operation(operation_id)
        with self._state_lock:
            if operation.state != "pending":
                return self._public_state(operation)
            epoch = self._cancellation_epoch
        from mobe.kernel import IdentityTransactionLock

        if not IdentityTransactionLock.is_held_in_process(operation.home):
            raise IdentityWorkerError(
                "IDENTITY_LOCK_REQUIRED",
                "identity transaction lock is not held in-process for home",
            )
        if time.monotonic() >= operation.deadline:
            return self._fail(
                operation,
                "DEVICE_CODE_EXPIRED",
                "the device code expired before authorization completed; "
                "re-run the identity stage",
                epoch=epoch,
            )
        with self._state_lock:
            if not self._can_progress(operation, epoch):
                return self._public_state(operation)
            authorization = operation.authorization
        if authorization is None:
            return self._fail(
                operation,
                "IDENTITY_WORKER_FAILURE",
                "identity authorization state is no longer available",
                epoch=epoch,
            )
        try:
            result = operation.client.poll_device_token_once(
                operation.endpoints, operation.profile, authorization
            )
        except IdentityError as error:
            if error.code == "ISSUER_UNREACHABLE":
                with self._state_lock:
                    if not self._can_progress(operation, epoch):
                        return self._public_state(operation)
                if time.monotonic() >= operation.deadline:
                    return self._fail(
                        operation,
                        "DEVICE_CODE_EXPIRED",
                        f"the device code expired while the issuer was unreachable: {error}",
                        epoch=epoch,
                    )
                return self._public_state(operation)
            with self._state_lock:
                if not self._can_progress(operation, epoch):
                    return self._public_state(operation)
                return self._fail(operation, error.code, str(error), error.data, epoch=epoch)
        if result.outcome == "pending":
            with self._state_lock:
                if not self._can_progress(operation, epoch):
                    return self._public_state(operation)
                return self._public_state(operation)
        if result.outcome == "slow_down":
            from .credentials.oidc import interval_after_slow_down

            with self._state_lock:
                if not self._can_progress(operation, epoch):
                    return self._public_state(operation)
                operation.interval = interval_after_slow_down(operation.interval)
                return self._public_state(operation)
        return self._commit_tokens(operation, result, epoch)

    def cancel(self, operation_id: str) -> IdentityPublicState:
        with self._state_lock:
            operation = self._require_operation(operation_id)
            if operation.state == "pending":
                self._cancellation_epoch += 1
                operation.state = "cancelled"
                operation.receipt = {
                    "credentialCommitted": False,
                    "settingsCommitted": False,
                }
                operation.clear_secrets()
            return self._public_state(operation)

    def close(self) -> None:
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            self._cancellation_epoch += 1
            if self._op is not None:
                self._op.clear_secrets()

    @staticmethod
    def settle_login_refresh(home: Path, timeout: float) -> None:
        """Before the process ends: send no new refresh, wait at most ``timeout`` for the running one."""

        from .credentials.refresh import settle_login_refresh

        settle_login_refresh(home, timeout)

    @staticmethod
    def login_expired(home: Path) -> bool:
        """Whether this process has seen that the stored login can no longer be refreshed."""

        from .credentials.mailbox.auth import login_expired

        return login_expired(home)

    def mint_org_join_proof(
        self,
        home: Path,
        *,
        issuer: str,
        uid: str,
        keys: Callable[[str], Mapping[str, object]],
        transport: HttpTransport,
        timeout: float = _MINT_TIMEOUT_SECONDS,
    ) -> Any:
        """Mint a single-use org-join proof for ``uid`` from this home's login."""

        from mobe.kernel import IdentityTransactionBusy, IdentityTransactionLock

        from .credentials.mint import mint_org_join_proof

        target = Path(home)
        return mint_org_join_proof(
            target,
            issuer=issuer,
            uid=uid,
            keys=keys,
            acquire_lock=lambda wait: IdentityTransactionLock.acquire(
                target, timeout=_MINT_TIMEOUT_SECONDS if wait is None else wait
            ),
            busy=IdentityTransactionBusy,
            transport=transport,
            timeout=timeout,
        )

    def create_org_request_mailbox(
        self,
        home: Path,
        *,
        resolve_principal: Callable[[], Any],
        transport: HttpTransport,
        wire_contract: Any = None,
    ) -> Any:
        """Build a credential-owned ``OrgRequestMailboxPort`` bound to ``home`` and ``transport``."""

        from mobe.kernel import IdentityTransactionBusy, IdentityTransactionLock

        from .credentials.mailbox import OrgRequestMailboxService

        target = Path(home)
        return OrgRequestMailboxService(
            target,
            resolve_principal=resolve_principal,
            transport=transport,
            acquire_lock=lambda wait: IdentityTransactionLock.acquire(
                target, timeout=_MINT_TIMEOUT_SECONDS if wait is None else wait
            ),
            busy=IdentityTransactionBusy,
            wire_contract=wire_contract,
        )

    def create_org_registry_claim(
        self,
        home: Path,
        *,
        resolve_principal: Callable[[], Any],
        transport: HttpTransport,
        wire_contract: Any = None,
        validate_locator: Callable[[str, str, str], None] | None = None,
    ) -> Any:
        """Build a credential-owned ``OrgRegistryClaimPort`` bound to ``home`` and ``transport``."""

        from mobe.kernel import IdentityTransactionBusy, IdentityTransactionLock

        from .credentials.org_registry import OrgRegistryClaimService

        target = Path(home)
        return OrgRegistryClaimService(
            target,
            resolve_principal=resolve_principal,
            transport=transport,
            acquire_lock=lambda wait: IdentityTransactionLock.acquire(
                target, timeout=_MINT_TIMEOUT_SECONDS if wait is None else wait
            ),
            busy=IdentityTransactionBusy,
            wire_contract=wire_contract,
            validate_locator=validate_locator,
        )

    def with_access_token(
        self,
        home: Path,
        *,
        issuer: str,
        client_id: str,
        transport: HttpTransport,
        action: Callable[
            [Callable[[str, Mapping[str, object]], tuple[int, Any]], Callable[[str], Any]],
            Any,
        ],
        timeout: float = _MINT_TIMEOUT_SECONDS,
        lock_held: bool = False,
    ) -> Any:
        """Refresh once and run an action with a token-bearing JSON POST."""

        from datetime import UTC

        from mobe.kernel import IdentityTransactionBusy, IdentityTransactionLock

        from .credentials.credential_store import write_login_credential
        from .credentials.oidc import OidcClient
        from .credentials.refresh import refresh_locked

        target = Path(home)
        if not target.is_dir():
            raise IdentityWorkerError("HOME_UNAVAILABLE", "home is not a directory")
        parsed_issuer = urlsplit(issuer)
        if (parsed_issuer.scheme not in {"http", "https"}
                or not parsed_issuer.hostname
                or parsed_issuer.username is not None
                or parsed_issuer.password is not None
                or parsed_issuer.fragment):
            raise IdentityError("ISSUER_UNREACHABLE", "issuer is not an absolute origin")
        issuer_port = parsed_issuer.port or (443 if parsed_issuer.scheme == "https" else 80)
        issuer_origin = (parsed_issuer.scheme, parsed_issuer.hostname.lower(), issuer_port)
        deadline = time.monotonic() + timeout

        def remaining() -> float:
            return max(0.05, deadline - time.monotonic())

        def run() -> Any:
            client = OidcClient(transport)
            profile = AuthProfile(issuer=issuer, client_id=client_id)
            tokens = refresh_locked(
                target,
                issuer=issuer,
                client_id=client_id,
                fetch_endpoints=lambda wait: client.fetch_endpoints(profile, timeout=wait),
                post_token=client.post_refresh,
                write_credential=write_login_credential,
                now=lambda: datetime.now(UTC),
                remaining=remaining,
            )

            def post_json(url: str, document: Mapping[str, object]) -> tuple[int, Any]:
                parsed = urlsplit(url)
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                if ((parsed.scheme, (parsed.hostname or "").lower(), port) != issuer_origin
                        or parsed.username is not None or parsed.password is not None
                        or parsed.fragment):
                    raise IdentityError(
                        "ISSUER_UNREACHABLE",
                        "refusing a bearer POST to another origin",
                    )
                return client.request_json_body(
                    url,
                    document=document,
                    headers={"Authorization": f"Bearer {tokens.access_token}"},
                    timeout=remaining(),
                )

            def get_json(url: str) -> Any:
                status, payload = client.request_json(url, timeout=remaining())
                if not 200 <= status < 300:
                    raise IdentityError(
                        "ISSUER_UNREACHABLE",
                        f"issuer answered HTTP {status} for a public document",
                    )
                return payload

            return action(post_json, get_json)

        if lock_held:
            if not IdentityTransactionLock.is_held_in_process(target):
                raise IdentityWorkerError(
                    "IDENTITY_LOCK_REQUIRED", "identity transaction lock is not held"
                )
            return run()
        try:
            lock = IdentityTransactionLock.acquire(target, timeout=timeout)
        except IdentityTransactionBusy as error:
            raise IdentityWorkerError(
                "IDENTITY_LOCK_REQUIRED", "identity transaction is busy"
            ) from error
        with lock:
            return run()

    def revoke_refresh_token(
        self,
        home: Path,
        *,
        issuer: str,
        client_id: str,
        transport: HttpTransport,
        timeout: float = _REVOKE_TIMEOUT_SECONDS,
        lock_held: bool = False,
    ) -> str:
        """Revoke this home's refresh token at the issuer once; return the outcome word."""

        from mobe.kernel import IdentityTransactionBusy, IdentityTransactionLock

        target = Path(home)
        deadline = time.monotonic() + timeout

        def remaining() -> float:
            return max(_REVOKE_MIN_WAIT_SECONDS, deadline - time.monotonic())

        if not target.is_dir():
            return "skipped"
        if lock_held:
            if not IdentityTransactionLock.is_held_in_process(target):
                return "skipped"
            return self._revoke_locked(target, issuer, client_id, transport, remaining)
        try:
            lock = IdentityTransactionLock.acquire(target, timeout=timeout)
        except (IdentityTransactionBusy, OSError):
            return "skipped"
        with lock:
            return self._revoke_locked(target, issuer, client_id, transport, remaining)

    @staticmethod
    def _revoke_locked(
        home: Path,
        issuer: str,
        client_id: str,
        transport: HttpTransport,
        remaining: Callable[[], float],
    ) -> str:
        from datetime import UTC

        from .credentials.refresh import revoke_refresh_token

        try:
            return revoke_refresh_token(
                home,
                issuer=issuer,
                client_id=client_id,
                transport=transport,
                now=lambda: datetime.now(UTC),
                remaining=remaining,
            )
        except Exception:
            return "unreachable"

    def stderr_text(self) -> str:
        """Retained for diagnostic call-site compatibility; in-process runs emit none."""

        return ""

    def _commit_tokens(
        self, operation: _Operation, result: Any, epoch: int
    ) -> IdentityPublicState:
        access_token = result.access_token
        refresh_token = result.refresh_token
        if access_token is None or refresh_token is None:
            return self._fail(
                operation,
                "TOKEN_RESPONSE_INVALID",
                "token response did not carry both access and refresh tokens",
                epoch=epoch,
            )
        with self._state_lock:
            if not self._can_progress(operation, epoch):
                return self._public_state(operation)
        try:
            owner, subject = operation.client.fetch_userinfo(
                operation.endpoints, access_token
            )
        except IdentityError as error:
            with self._state_lock:
                if not self._can_progress(operation, epoch):
                    return self._public_state(operation)
                return self._fail(operation, error.code, str(error), error.data, epoch=epoch)
        self._before_commit_identity(operation, epoch)
        with self._state_lock:
            if not self._can_progress(operation, epoch):
                operation.clear_secrets()
                return self._public_state(operation)
            from mobe.kernel import IdentityTransactionLock

            if not IdentityTransactionLock.is_held_in_process(operation.home):
                operation.clear_secrets()
                raise IdentityWorkerError(
                    "IDENTITY_LOCK_REQUIRED",
                    "identity transaction lock is not held in-process for home",
                )
            from .credentials.flow import commit_identity
            from .identity_record import read_identity_snapshot

            try:
                if not self._can_progress(operation, epoch):
                    operation.clear_secrets()
                    return self._public_state(operation)
                receipt = commit_identity(
                    permit=operation.permit,
                    profile=operation.profile,
                    home=operation.home,
                    owner=owner,
                    subject=subject,
                    refresh_token=refresh_token,
                    environ=os.environ,
                    now_epoch=int(time.time()),
                )
            except IdentityError as error:
                return self._fail(operation, error.code, str(error), error.data, epoch=epoch)
            committed_owner = read_identity_snapshot(operation.home).owner or owner
            operation.state = "committed"
            operation.owner = committed_owner
            operation.issuer = operation.profile.issuer
            operation.user_id = subject
            operation.receipt = dict(receipt)
            operation.clear_secrets()
            return self._public_state(operation)

    def _require_operation(self, operation_id: str) -> _Operation:
        with self._state_lock:
            if self._closed:
                raise IdentityWorkerError("IDENTITY_WORKER_CLOSED", "service is closed")
            if self._op is None:
                raise IdentityWorkerError(
                    "NO_OPERATION", "identity service has no started operation"
                )
            if operation_id != self._op.operation_id:
                raise IdentityWorkerError(
                    "OPERATION_MISMATCH", "operation id does not match this service"
                )
            return self._op

    def _can_progress(self, operation: _Operation, epoch: int) -> bool:
        return (
            not self._closed
            and self._op is operation
            and operation.state == "pending"
            and self._cancellation_epoch == epoch
        )

    def _before_commit_identity(self, operation: _Operation, epoch: int) -> None:
        del operation, epoch

    def _fail(
        self,
        operation: _Operation,
        code: str,
        message: str,
        data: Mapping[str, Any] | None = None,
        *,
        epoch: int | None = None,
    ) -> IdentityPublicState:
        with self._state_lock:
            if epoch is not None and not self._can_progress(operation, epoch):
                return self._public_state(operation)
            operation.state = "failed"
            operation.error_code = code
            operation.error_message = message
            operation.receipt = dict(data or {})
            operation.clear_secrets()
            return self._public_state(operation)

    @staticmethod
    def _public_state(operation: _Operation) -> IdentityPublicState:
        return IdentityPublicState(
            operation_id=operation.operation_id,
            state=operation.state,
            owner=operation.owner,
            issuer=operation.issuer,
            user_id=operation.user_id,
            receipt=dict(operation.receipt or {}),
            error_code=operation.error_code,
            error_message=operation.error_message,
            retry_after_seconds=(
                float(operation.interval) if operation.state == "pending" else None
            ),
        )


__all__ = ["IdentityCredentialService"]
