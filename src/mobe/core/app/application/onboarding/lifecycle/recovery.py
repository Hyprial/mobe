# Decision record (Z-3, owner decision 2026-11-16: auto-complete on serving start):
# - Scope.  A daemon that starts serving on a home whose owner is committed but
#   whose device registration or initialize never finished completes that work
#   itself.  Nothing is exposed to outside callers: ``device.ensure`` and
#   ``initialize`` stay bootstrap-only in the request catalog, and this module
#   is reached only from ``ServingOnboardingGateway.on_daemon_ready``.
# - Readiness is never held hostage.  Device provisioning is a local ``genkey``
#   subprocess of the Tailcat sidecar, bounded at 15 s; it does not reach the
#   network.  A damaged journal can still fail at any read.  The whole recovery
#   therefore runs on one daemon thread started from the ready hook; the hook
#   returns at once, so the ready signal, the pid file and the accept loop never
#   wait on it, and no join happens on the start path.  The budget the start
#   path pays is the cost of creating a thread.
# - Shutdown.  The daemon shutdown path does not call ``close``; only
#   ``ServingOnboardingGateway.close`` does, and the tests are its callers.  At
#   process exit the thread is a daemon thread that is simply left behind.  That
#   is safe: every journal write is temp file + fsync + replace, so a write is
#   all or nothing, and a device receipt left ``pending`` is reconciled to
#   ``unknown`` by the next start.  ``close`` waits a bounded 2 s and abandons
#   the thread otherwise.
# - Fault isolation.  Every exception, whether from the identity read, the
#   journal read, the provisioner or a receipt transition, is logged and leaves
#   state exactly as it was; a half-done sequence is safe because each step is
#   a separate durable receipt transition and the next start re-evaluates from
#   the durable facts.  An unreadable journal is never repaired here.
# - Bounded growth (F3).  A failed attempt used to append a device receipt per
#   serving start, and the journal is capped (4 MiB, 10,000 records), so a
#   service-manager restart loop could fill it and then fail every journal write,
#   logout and login included.  Recovery now writes a ``pending`` receipt, and
#   its ``failed``/``unknown`` outcome, only while the owner has fewer than
#   ``_MAX_FAILURE_RECEIPTS`` failed/unknown device receipts on the recovery
#   surface.  Beyond that the provisioner is still attempted on every start, so
#   a later healthy start recovers, but a failure is logged only and writes
#   nothing; a success begins and marks the ``ready`` receipt after the fact.
#   The store cannot mark a receipt that was never begun, so this order (attempt,
#   then begin+ready) is the one safe form of "attempt without a receipt".  The
#   cost is that a crash inside an over-budget attempt leaves no pending receipt;
#   the public device record, not the receipt, decides ``deviceReady``, and the
#   provisioner adopts or rewrites that record idempotently, so nothing is
#   misreported.  The journal caps are untouched and no record is deleted.
# - Truthfulness.  A failed attempt writes ``failed``/``unknown`` on the device
#   receipt it opened and nothing else, so ``onboarding.status`` keeps
#   reporting ``initialized: false`` / ``deviceReady: false`` and the existing
#   ``nextActions``.  The initialize receipt is marked completed only after the
#   public device record has been read back for the same owner.  While the
#   provisioning is running ``nextActions`` still lists ``device.ensure``, which
#   a serving caller is refused; this is transient and known (KP-094).
# - Retry. When machine identity is readable at startup, first device
#   registration is attempted once, with no in-process retry of that direct
#   attempt. If identity is initially unreadable, startup queues a retry, and
#   a registration failure in that callback can be retried. Each attempt uses
#   a fresh operation key, so a terminal ``failed``/``unknown`` device receipt
#   from an earlier attempt never blocks the next one.
# - Account identities only.  Recovery acts only when the snapshot is a
#   login-committed OIDC identity; a legacy or local owner is not an account the
#   login flow committed, so nothing is provisioned or fabricated for it.
# - Owner binding.  Only receipts whose ``account_owner`` equals the owner read
#   from the public identity snapshot are touched.  ``auth.logout`` never removes
#   ``device.json``, so after an account switch the record may belong to the
#   previous owner.  Bootstrap ``device.ensure`` does not look at that record's
#   owner either: it calls the provisioner for the current owner, which adopts
#   the old device id and rewrites the record.  Recovery does exactly that
#   through the same ``TailcatDeviceProvisioner`` (F1), instead of skipping.  The
#   owner is read again after provisioning, so a logout or account change during
#   the wait aborts before the initialize receipt moves.  New receipts live
#   on a dedicated per-owner recovery surface, so one owner's receipts can never
#   collide with another owner's on the same home.
# - Identity used.  The only identity is the owner the committed local identity
#   already proves (it was committed by the login the user completed); the
#   daemon invents none.  The catalog declares ``begin_device`` and
#   ``accept_initialize`` for the bootstrap/local-bootstrap pair, and this
#   recovery finishes the very bootstrap that an earlier daemon generation
#   started, so it builds that pair internally, never from request input, which
#   keeps the request catalog and its OpenAPI untouched.  Transitions on
#   receipts that already exist use the surface stored on the receipt itself.
# - Why serving initialize uses a no-op promotion and completes at once.  The
#   bootstrap promotion quiesces the bootstrap wire host and hands the home to a
#   serving generation.  Here the daemon is already the serving generation, so
#   there is nothing to quiesce or hand over; the promotion callback is a no-op
#   and the receipt is moved straight from ``promoting`` to ``completed``,
#   which is what the initialize receipt attests: owner committed plus device
#   registered, both verified immediately before.  An ``accepted`` receipt is
#   skipped, because the store allows no ``accepted`` to ``completed`` move and
#   journal reconciliation has already turned any ``accepted`` or ``promoting``
#   receipt of a dead writer into ``unknown`` before this runs.  A live writer's
#   ``accepted`` cannot exist on a fresh serving start: opening the journal
#   refuses while an earlier writer is alive, and this process has written none.
# - Failed initialize (F2).  ``BootstrapRuntime.run_daemon`` marks the receipt
#   ``failed`` when the application factory raises, with owner and device both
#   committed.  A fresh initialize with a new operation key is started whenever
#   the owner has no completed and no resumable (``promoting``/``unknown``)
#   receipt and no ``accepted`` one, that is, none or only terminal ``failed``,
#   ``cancelled`` ones (the store has no ``expired`` initialize state).  The old
#   failed receipt is never modified.
# Decision record (Z-5, owner decision 2026-11-18: first login is one daemon operation):
# - A start that promoted a bootstrap runs this pass too.  A first login the
#   daemon drove may reach serving with the device not registered (the login
#   succeeds, the device is marked not ready) and the initialize receipt left
#   ``promoting``; this pass is how that device is registered and that receipt
#   completed, with the retry rules above.
# - For an already registered device, serving start attempts offline signing
#   key recovery before checking for ``already-complete``. A switch to a saved
#   key archives the displaced record. This offline step and its retries never
#   generate or bind a signing key. First device provisioning and its deferred
#   retry can run the login step that generates and binds a key.
#   The key steps run under the home identity transaction and recheck the owner.
#   The state directory is the parent of the journal.
# Decision record (service grant device encryption key, 2026-11-26: the device encryption key):
# - This pass is where serving start ensures the device's encryption key, the
#   one other member devices seal a service credential to.  It runs on every
#   serving start and on every relogin, ahead of the early ``already-complete``
#   return: a device registered before the key existed has nothing else to
#   recover and would otherwise never get one.  The publish path alone is not
#   enough, because it needs an org to publish into and a sidecar address.
# - The key is a ``user`` kind key, bound to the committed account and this
#   device record; ``device_key.encryption_key_reader`` holds what counts as
#   a complete account.  A relogin reads them again, so the key belongs to the
#   account that is committed now and never to the one recovery started with.
# - The step runs under the home identity transaction lock.  The key store's
#   own file lock does not cover the identity files: without the transaction
#   lock a concurrent login could swap ``settings.json`` and ``device.json``
#   between the two reads.  The step reads the committed account and the device
#   uid in that one locked read and never re-reads ``device.json``.
# - The launch owner can lend its identity transaction to the offline key
#   steps through the ready hook. The lock stays held until the borrowed step
#   returns even if startup has reached the accept loop. Once startup releases
#   its ownership, later steps acquire with a bounded wait and skip on busy.
#   Key readiness is independent of whether device recovery completes.
# - ``user_key_ready`` runs after each key step that left a usable key, once the
#   identity transaction is released. A hand-over of the public key that met a
#   quarantined record has already ended, and a switch to a saved key changes
#   the public key, so the daemon marks a new hand-over here. A failure of the
#   callback is logged and never changes the result of the key step.
"""Complete unfinished device registration and initialize when serving starts."""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from mobe.kernel import ipc_errors, machine_identity, MachineIdentity, OnboardingGatewayError
from mobe.identity import (
    OIDC_IDENTITY_MODE,
    IdentityRecordError,
    IdentityTransactionLock,
    read_device_record,
    read_identity_snapshot,
)
from mobe.kernel import IdentityTransactionBusy

from mobe.core.app.onboarding.operations import journal
from mobe.core.app.onboarding.operations.service import OperationService
from mobe.core.domain.cells.kinds.org.network.device_key import ensure_encryption_key
from mobe.core.edge.api.request_catalog.onboarding.specs import DEVICE_ENSURE_FAILED
from mobe.core.edge.api.request_catalog.onboarding.state import (
    CallContext,
    OperationRecord,
    Surface,
)
from mobe.core.app.user_key.login_key import ensure_login_user_key

from ..user_key_wire import user_key_block


_RETRY_SERVING_START = "serving-start"

_LOG = logging.getLogger("mobe.daemon.onboarding.recovery")
_CLOSE_JOIN_SECONDS = 2.0
_KEY_LOCK_SECONDS = 5.0
_IDENTITY_RETRY_KEY = "machine-identity-key-retry"
_IDENTITY_RETRY_INITIAL_SECONDS = 5.0
_IDENTITY_RETRY_MAX_SECONDS = 300.0
_IDENTITY_RETRY_FAILURE_LIMIT = 3
_IdentityRetryMode = Literal["existing-device", "startup-provisioning", "full"]
_RETRYABLE_KEY_CODES = frozenset(
    {
        ipc_errors.USER_KEY_ABSENT,
        ipc_errors.USER_KEY_UNBOUND,
        ipc_errors.USER_KEY_QUARANTINED,
        "KEY_UNAVAILABLE",
        DEVICE_ENSURE_FAILED,
    }
)
_RESUMABLE = frozenset({"promoting", "unknown"})
_TERMINAL_FAILURES = frozenset({"failed", "cancelled"})
_MAX_FAILURE_RECEIPTS = 8

__all__ = ["ServingRecovery"]


def _default_provisioner() -> Any:
    from ..provisioning import TailcatDeviceProvisioner

    return TailcatDeviceProvisioner()


class ServingRecovery:
    """One fault-isolated, off-thread recovery attempt per serving start."""

    def __init__(
        self,
        *,
        operations: OperationService,
        home: Path,
        identity_reader: Callable[[Path], Any] = read_identity_snapshot,
        device_reader: Callable[[Path], Any] = read_device_record,
        journal_reader: Callable[[Path], Any] = journal.read_journal,
        provisioner: Any | None = None,
        user_key: Callable[[Path, Path, str, Any, MachineIdentity], Any] = ensure_login_user_key,
        encryption_key: Callable[[Path, Path, MachineIdentity], Any] | None = ensure_encryption_key,
        scheduler: Any | None = None,
    ) -> None:
        self._operations = operations
        self._home = Path(home)
        self._user_key = user_key
        self._encryption_key = encryption_key
        self._identity_reader = identity_reader
        self._device_reader = device_reader
        self._journal_reader = journal_reader
        self._provisioner = provisioner
        self._scheduler = scheduler
        self.user_key_ready: Callable[[], None] | None = None
        self._lock = threading.Lock()
        self._run_lock = threading.Lock()
        self._retry_queue_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._closed = False
        self._retry_generation = 0
        self._retry_mode: _IdentityRetryMode | None = None
        self._retry_delay = _IDENTITY_RETRY_INITIAL_SECONDS
        self._retry_failures = 0

    def start(self, *, borrow_identity: Callable[[], AbstractContextManager[bool]] | None = None) -> None:
        """Begin the single attempt of this start; never raises, never waits."""

        with self._lock:
            if self._thread is not None or self._closed:
                return
            thread = threading.Thread(
                target=self._run_background,
                args=(borrow_identity,),
                name="onboarding-serving-recovery",
                daemon=True,
            )
            self._thread = thread
        try:
            thread.start()
        except Exception:
            _LOG.warning("serving recovery thread did not start", exc_info=True)

    def join(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds; True when no attempt is running."""

        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._retry_mode = None
        if self._scheduler is not None:
            self._scheduler.cancel(_IDENTITY_RETRY_KEY)
        self.join(_CLOSE_JOIN_SECONDS)

    def interrupted_first_login(self) -> OperationRecord | None:
        """Match a dead first-login controller before serving recovery completes its receipt."""
        state = self._journal_reader(self._operations.root)
        if state is None:
            return None
        records = state.snapshot.records
        init = [r for r in records if r.kind == "initialize" and r.state in _RESUMABLE | {"completed"}]
        if len(init) != 1 or init[0].state != "unknown":
            return None
        receipt = init[0]
        if not receipt.account_owner or not re.fullmatch(r"first-login-initialize-[0-9a-f]{32}", receipt.operation_key):
            return None
        logins = [r for r in records if r.kind in ("login", "register") and r.state == "authenticated"]
        if len(logins) != 1 or any(r.kind == "logout" for r in records):
            return None
        login = logins[0]
        controllers = {op: (pid, birth) for op, pid, birth in state.controller_identities}
        if (
            login.account_owner == receipt.account_owner
            and login.surface.home_binding == receipt.surface.home_binding
            and login.surface.host_control_session_id == receipt.surface.host_control_session_id
            and login.surface.view_session_id == receipt.surface.view_session_id
            and controllers[login.operation_id] == controllers[receipt.operation_id]
        ):
            return receipt
        return None

    def recovered(self, receipt: OperationRecord) -> bool:
        owner = self._owner()
        if self._closed or owner is None or owner != receipt.account_owner:
            return False
        result = self._operations.get(self._context(receipt.surface, owner), receipt.operation_id)
        return result.state == "completed" and result.account_owner == owner

    def _run_background(self, borrow_identity: Callable[[], AbstractContextManager[bool]] | None) -> None:
        try:
            self.run(borrow_identity=borrow_identity)
        except OnboardingGatewayError as error:
            _LOG.warning(
                "serving recovery refused: %s; see %s", error.code, error.data["guide"]
            )

    def run(self, *, borrow_identity: Callable[[], AbstractContextManager[bool]] | None = None) -> str:
        """Run one attempt synchronously, refusing a retired home explicitly."""

        with self._run_lock:
            try:
                return self._recover(borrow_identity)
            except Exception as error:
                if (
                    isinstance(error, OnboardingGatewayError)
                    and error.code == ipc_errors.IDENTITY_SOURCE_UNAVAILABLE
                    and isinstance(error.data, dict)
                    and isinstance(error.data.get("guide"), str)
                ):
                    raise
                _LOG.warning(
                    "serving onboarding recovery failed; state left untouched",
                    exc_info=True,
                )
                return "failed"

    def recover_relogin(self, expected_owner: str) -> dict[str, Any]:
        """Complete device, user key and initialize for a relogin without revoking identity."""

        from ..first_login.completion import authored_error

        with self._run_lock:
            owner = self._owner()
            if owner is None or owner != expected_owner:
                return _relogin_device_block(
                    ready=False,
                    error=authored_error(ipc_errors.IDENTITY_UNBOUND),
                )
            current_identity = self._current_machine_identity()
            device = self._device_reader(self._home)
            if device is not None and getattr(device, "owner", None) != owner:
                _LOG.info("device record belongs to another owner; re-provisioning")
                device = None
            state = self._journal_reader(self._operations.root)
            records = () if state is None else tuple(state.snapshot.records)
            mine = [
                record
                for record in records
                if record.kind == "initialize" and record.account_owner == owner
            ]
            self._reset_identity_retry(cancel_pending=self._identity_unreadable(current_identity))
            if device is None:
                device, error_code = self._provision_with_error(owner, records, current_identity)
                if device is None:
                    return _relogin_device_block(
                        ready=False,
                        error=authored_error(error_code or DEVICE_ENSURE_FAILED),
                    )
                if self._owner() != owner:
                    _LOG.info("owner changed during device provisioning; stopping")
                    return _relogin_device_block(
                        ready=False,
                        error=authored_error(ipc_errors.IDENTITY_UNBOUND),
                    )
            encryption_ready = self._ensure_encryption_key(owner, device, current_identity)
            key_state = self._ensure_user_key(owner, device, current_identity)
            if encryption_ready and key_state is not None and key_state["state"] != "unavailable":
                self._reset_identity_retry(cancel_pending=True)
            resumed = [record for record in mine if record.state in _RESUMABLE]
            for record in resumed:
                self._complete(record, owner)
            if not resumed and not any(record.state == "completed" for record in mine):
                self._initialize_fresh(owner)
            return _relogin_device_block(ready=True, record=device, user_key=key_state)

    def _owner(self) -> str | None:
        try:
            identity = self._identity_reader(self._home)
            identity.require_supported_mode()
        except IdentityRecordError as error:
            if error.code != ipc_errors.IDENTITY_SOURCE_UNAVAILABLE:
                raise
            raise OnboardingGatewayError(error.code, str(error), error.data) from error
        owner = identity.owner
        if identity.mode != OIDC_IDENTITY_MODE or not isinstance(owner, str) or not owner:
            return None
        return owner

    def _context(self, surface: Surface, owner: str) -> CallContext:
        return CallContext(
            surface=surface,
            phase="bootstrap",
            caller="local-bootstrap",
            owner=owner,
        )

    def _recovery_surface(self, owner: str) -> Surface:
        return Surface(
            home_binding=str(self._home),
            host_control_session_id="daemon-serving-recovery",
            view_session_id="serving-recovery-"
            + sha256(owner.encode("utf-8")).hexdigest()[:16],
            transport_generation="serving-recovery",
        )

    def _recover(self, borrow_identity: Callable[[], AbstractContextManager[bool]] | None) -> str:
        owner = self._owner()
        if owner is None:
            return "no-owner"
        current_identity = self._current_machine_identity()
        device = self._device_reader(self._home)
        if device is not None and getattr(device, "owner", None) != owner:
            _LOG.info("device record belongs to another owner; re-provisioning")
            device = None
        self._ensure_encryption_key(owner, device, current_identity, retry_mode="existing-device",
                                    borrow_identity=borrow_identity)
        state = self._journal_reader(self._operations.root)
        records = () if state is None else tuple(state.snapshot.records)
        mine = [
            record
            for record in records
            if record.kind == "initialize" and record.account_owner == owner
        ]
        if device is not None:
            self._ensure_user_key(owner, device, current_identity, existing_only=True,
                                  borrow_identity=borrow_identity)
            if any(r.state == "completed" for r in mine):
                return "already-complete"
        if device is None:
            device, _ = self._provision_with_error(owner, records, current_identity,
                                                   retry_mode="startup-provisioning")
            if device is None:
                return "device-failed"
            if self._owner() != owner:
                _LOG.info("owner changed during device provisioning; stopping")
                return "owner-changed"
            self._ensure_encryption_key(owner, device, current_identity, borrow_identity=borrow_identity)
            self._ensure_user_key(owner, device, current_identity)
        resumed = [record for record in mine if record.state in _RESUMABLE]
        for record in resumed:
            self._complete(record, owner)
        if all(record.state in _TERMINAL_FAILURES for record in mine):
            self._initialize_fresh(owner)
            return "initialized"
        return "resumed" if resumed else "nothing-to-resume"

    def _current_machine_identity(self) -> MachineIdentity:
        try:
            return machine_identity()
        except Exception:
            return MachineIdentity("unreadable", "unknown", None)

    def _identity_unreadable(self, identity: MachineIdentity) -> bool:
        return identity.status == "unreadable"

    def _reset_identity_retry(self, *, cancel_pending: bool) -> None:
        with self._retry_queue_lock:
            with self._lock:
                self._retry_failures = 0
                self._retry_delay = _IDENTITY_RETRY_INITIAL_SECONDS
                if not cancel_pending:
                    return
                pending = self._retry_mode is not None
                self._retry_generation += 1
                self._retry_mode = None
            if pending and self._scheduler is not None:
                self._scheduler.cancel(_IDENTITY_RETRY_KEY)

    def _schedule_identity_retry(self, mode: _IdentityRetryMode, *, previous_generation: int | None = None) -> None:
        if self._scheduler is None:
            return
        with self._retry_queue_lock:
            with self._lock:
                if self._closed or self._retry_mode is not None:
                    return
                if previous_generation is not None and previous_generation != self._retry_generation:
                    return
                self._retry_generation += 1
                generation = self._retry_generation
                delay = self._retry_delay
                self._retry_delay = min(_IDENTITY_RETRY_MAX_SECONDS, self._retry_delay * 2)
                self._retry_mode = mode
            try:
                queued = self._scheduler.schedule(_IDENTITY_RETRY_KEY, generation, delay, self._retry_identity_keys)
            except Exception as error:
                _LOG.warning("identity recovery retry was not scheduled: %s", type(error).__name__)
                queued = False
            if not queued:
                with self._lock:
                    if generation == self._retry_generation:
                        self._retry_mode = None

    def _retry_failed_step(self, mode: _IdentityRetryMode) -> None:
        """Retry a step that failed with a readable identity, a bounded number of times.

        Waiting for the identity itself has no limit: only the platform can end
        it.  A failed step may be permanent (a quarantined key, an unsupported
        store), so it stops here and the next daemon start or login tries again.
        """

        with self._lock:
            self._retry_failures += 1
            exhausted = self._retry_failures >= _IDENTITY_RETRY_FAILURE_LIMIT
        if exhausted:
            _LOG.warning("identity recovery stopped after repeated failures")
            return
        self._schedule_identity_retry(mode)

    def _retry_identity_keys(self, generation: int) -> None:
        with self._lock:
            if self._closed or generation != self._retry_generation or self._retry_mode is None:
                return
            mode = self._retry_mode
            self._retry_mode = None
        if not self._run_lock.acquire(blocking=False):
            self._schedule_identity_retry(mode, previous_generation=generation)
            return
        try:
            identity = self._current_machine_identity()
            if self._identity_unreadable(identity):
                self._schedule_identity_retry(mode)
                return
            owner = self._owner()
            if owner is None:
                return
            device = self._device_reader(self._home)
            if device is not None and getattr(device, "owner", None) != owner:
                _LOG.info("device record belongs to another owner; re-provisioning")
                device = None
            if device is None:
                if mode == "existing-device" or not self._retry_current(generation):
                    return
                state = self._journal_reader(self._operations.root)
                records = () if state is None else tuple(state.snapshot.records)
                device, _ = self._provision_with_error(owner, records, identity)
                if device is None:
                    self._retry_failed_step(mode)
                    return
                if not self._retry_current(generation) or self._owner() != owner:
                    _LOG.info("owner changed during identity retry provisioning; stopping")
                    return
                mode = "full"
            elif mode == "startup-provisioning":
                mode = "existing-device"
            if not self._retry_current(generation):
                return
            encryption_ready = self._ensure_encryption_key(owner, device, identity, retry_mode=mode)
            if not self._retry_current(generation):
                return
            user_key = self._ensure_user_key(owner, device, identity, existing_only=mode == "existing-device")
            retry_codes = _RETRYABLE_KEY_CODES if mode == "full" else (ipc_errors.USER_KEY_QUARANTINED,)
            if (not encryption_ready or user_key is None
                    or (user_key["state"] == "unavailable" and user_key.get("code") in retry_codes)):
                self._retry_failed_step(mode)
                return
            state = self._journal_reader(self._operations.root)
            records = () if state is None else tuple(state.snapshot.records)
            mine = [
                record
                for record in records
                if record.kind == "initialize" and record.account_owner == owner
            ]
            resumed = [record for record in mine if record.state in _RESUMABLE]
            for record in resumed:
                if not self._retry_current(generation):
                    return
                self._complete(record, owner)
            if not resumed and (
                not mine or all(record.state in _TERMINAL_FAILURES for record in mine)
            ):
                if not self._retry_current(generation):
                    return
                self._initialize_fresh(owner)
        except Exception as error:
            _LOG.warning("identity recovery retry failed: %s", type(error).__name__)
            self._retry_failed_step(mode)
            return
        finally:
            self._run_lock.release()
        with self._lock:
            if not self._closed and generation == self._retry_generation:
                self._retry_delay = _IDENTITY_RETRY_INITIAL_SECONDS
                self._retry_failures = 0

    def _retry_current(self, generation: int) -> bool:
        with self._lock:
            return not self._closed and generation == self._retry_generation

    @contextmanager
    def _key_transaction(self, borrow_identity: Callable[[], AbstractContextManager[bool]] | None) -> Iterator[None]:
        with borrow_identity() if borrow_identity is not None else nullcontext(False) as held:
            with nullcontext() if held else IdentityTransactionLock.acquire(self._home, timeout=_KEY_LOCK_SECONDS):
                yield

    def _ensure_encryption_key(
        self, owner: str, device: Any, identity: MachineIdentity | None = None, *,
        retry_mode: _IdentityRetryMode = "full",
        borrow_identity: Callable[[], AbstractContextManager[bool]] | None = None,
    ) -> bool:
        """Ensure this device's encryption key, isolating failures from device recovery."""

        if self._encryption_key is None or device is None:
            return True
        current_identity = identity if identity is not None else self._current_machine_identity()
        if self._identity_unreadable(current_identity):
            self._schedule_identity_retry(retry_mode)
            return False
        try:
            with self._key_transaction(borrow_identity):
                if self._owner() != owner:
                    _LOG.info("owner changed before the encryption key; skipping")
                    return True
                result = self._encryption_key(
                    self._home, Path(self._operations.root).parent, current_identity
                )
                return isinstance(result, dict)
        except IdentityTransactionBusy:
            _LOG.info("encryption key skipped: the identity transaction is busy")
        except Exception as error:
            _LOG.warning("encryption key was not ensured: %s", type(error).__name__)
        return False

    def _ensure_user_key(
        self, owner: str, device: Any, identity: MachineIdentity | None = None, *,
        existing_only: bool = False, borrow_identity: Callable[[], AbstractContextManager[bool]] | None = None,
    ) -> dict[str, Any] | None:
        current_identity = identity if identity is not None else self._current_machine_identity()
        if self._identity_unreadable(current_identity):
            self._schedule_identity_retry("existing-device" if existing_only else "full")
            return None
        answer: dict[str, Any] | None = None
        try:
            with self._key_transaction(borrow_identity):
                if self._owner() != owner:
                    _LOG.info("owner changed before the user key; skipping")
                    return None
                state_dir = Path(self._operations.root).parent
                if existing_only:
                    device = self._device_reader(self._home)
                    if device is None or getattr(device, "owner", None) != owner:
                        return None
                    result = ensure_login_user_key(self._home, state_dir, owner, device, current_identity,
                                                   existing_only=True)
                else:
                    result = self._user_key(self._home, state_dir, owner, device, current_identity)
                if isinstance(result, dict) and isinstance(result.get("state"), str):
                    _LOG.info("user key state: %s", result["state"])
                    answer = {"state": result["state"], "code": result.get("code")}
        except IdentityTransactionBusy:
            _LOG.info("user key skipped: the identity transaction is busy")
        except Exception as error:
            _LOG.warning("user key was not ensured: %s", type(error).__name__)
            answer = None
        if answer is not None and answer["state"] != "unavailable" and self.user_key_ready is not None:
            try:
                self.user_key_ready()
            except Exception as error:
                _LOG.warning("user key hand-over was not requested: %s", type(error).__name__)
        return answer

    def _complete(self, record: OperationRecord, owner: str) -> None:
        try:
            self._operations.mark_initialize(
                self._context(record.surface, owner),
                record.operation_id,
                "completed",
            )
        except Exception:
            _LOG.warning(
                "initialize receipt %s was not completed", record.operation_id,
                exc_info=True,
            )

    def _initialize_fresh(self, owner: str) -> None:
        context = self._context(self._recovery_surface(owner), owner)
        record = self._operations.accept_initialize(
            context,
            "serving-recovery-initialize",
            uuid4().hex,
            uuid4().hex,
            promotion=lambda _record: None,
        )
        if record.state in _RESUMABLE:
            self._operations.mark_initialize(context, record.operation_id, "completed")
        else:
            _LOG.warning("fresh initialize receipt stayed %s", record.state)

    def _provision_with_error(
        self,
        owner: str,
        records: tuple[OperationRecord, ...],
        identity: MachineIdentity,
        *,
        retry_mode: _IdentityRetryMode = "full",
    ) -> tuple[Any | None, str | None]:
        surface = self._recovery_surface(owner)
        context = self._context(surface, owner)
        if self._identity_unreadable(identity):
            self._schedule_identity_retry(retry_mode)
            return None, DEVICE_ENSURE_FAILED
        failures = sum(
            1
            for record in records
            if record.kind == "device"
            and record.account_owner == owner
            and record.surface.view_session_id == surface.view_session_id
            and record.surface.transport_generation == surface.transport_generation
            and record.state in ("failed", "unknown")
        )
        pending = None
        if failures < _MAX_FAILURE_RECEIPTS:
            pending = self._begin_device(context)
        provisioner = self._provisioner or _default_provisioner()
        try:
            device = provisioner.ensure(home=self._home, owner=owner)
            if getattr(device, "owner", None) != owner:
                raise ValueError("provisioned device belongs to another owner")
        except Exception as error:
            terminal = "unknown" if getattr(error, "outcome_unknown", False) else "failed"
            _LOG.warning("device provisioning did not complete: %s", error)
            if pending is not None:
                self._mark_device(context, pending.operation_id, terminal)
            code = getattr(error, "code", None)
            if not isinstance(code, str) or not code:
                code = (
                    ipc_errors.SUBMIT_OUTCOME_UNKNOWN
                    if terminal == "unknown"
                    else DEVICE_ENSURE_FAILED
                )
            return None, code
        if pending is None:
            pending = self._begin_device(context)
        self._operations.mark_device(context, pending.operation_id, "ready")
        return device, None

    def _begin_device(self, context: CallContext) -> OperationRecord:
        return self._operations.begin_device(
            context,
            "serving-recovery-device-" + uuid4().hex,
            uuid4().hex,
            uuid4().hex,
        )

    def _mark_device(self, context: CallContext, operation_id: str, state: str) -> None:
        try:
            self._operations.mark_device(context, operation_id, state)
        except Exception:
            _LOG.warning("device receipt %s was not marked %s", operation_id, state,
                         exc_info=True)


def _relogin_device_block(
    *,
    ready: bool,
    record: Any = None,
    user_key: dict[str, Any] | None = None,
    error: dict[str, str] | None = None,
) -> dict[str, Any]:
    if ready:
        return {
            "ready": True,
            "deviceId": record.device_id,
            "keyGeneration": record.key_generation,
            "userKey": user_key_block(user_key),
            "error": None,
            "retry": None,
        }
    from ..first_login.completion import authored_error

    return {
        "ready": False,
        "deviceId": None,
        "keyGeneration": None,
        "userKey": {"state": "unavailable", "code": ipc_errors.USER_KEY_ABSENT},
        "error": dict(error) if error is not None else authored_error(DEVICE_ENSURE_FAILED),
        "retry": _RETRY_SERVING_START,
    }
