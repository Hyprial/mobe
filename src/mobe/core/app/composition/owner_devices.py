"""Serve an installed receiving selection using this home's confirmed device identity."""

from dataclasses import replace
import sqlite3
from threading import RLock

from mobe.core.app.composition.cell_delivery.approval import verified_local_registry
from mobe.core.app.composition.cell_delivery.owner import compose_owner_receiver
from mobe.core.app.composition.cell_delivery.peer import compose_selected_sender, signed_sender_scope
from mobe.core.domain.cells.kinds.user.interface import operation_identity
from mobe.core.runtime.ports.interface import HandoffError, UserDeliveryResult
from mobe.identity import read_login_generation
from mobe.kernel import ipc_errors


class ServingOwnerDevices:
    """Bind a signed device listener to a specific serving login generation."""

    def __init__(self, app, session, keys):
        self.app = app
        self.session = session
        self.keys = keys
        self.lock = RLock()
        self.closed = False
        self.feed_reads = None
        self._sender = self._scope = None
        self.generation = self.service = self.listener = None

    @property
    def sender(self):
        with self.lock:
            scope = signed_sender_scope(self.app)
            if self._scope != scope:
                self._sender = compose_selected_sender(self.app, self.session, self.keys)
                self._scope = scope
            return self._sender

    def _unbind(self):
        if self.service and self.service._installed():
            self.app._owner_device_installation = None
        listener, self.listener = self.listener, None
        self.generation = self.service = None
        if listener is not None:
            listener.close()

    def close(self):
        with self.lock:
            self.closed = True
            self._unbind()
            self._stop_feed()

    def _stop_feed(self):
        reads, self.feed_reads = self.feed_reads, None
        if reads is not None:
            reads.close()
            reads.channel.close()

    def restore_feed(self):
        from mobe.core.app.composition.feed_recovery.install import install

        with self.lock:
            self._stop_feed()
            if not self.closed:
                self.feed_reads = install(self.app, self.session, self.keys)

    def restore_selected(self):
        self.restore_feed()
        uid = self.app._bound_inbox_uid()
        if uid is not None:
            self.current("user:" + uid)

    def current(self, target):
        with self.lock:
            if self.closed:
                return None
            generation = read_login_generation(self.app.mobe_home)
            if self.service and (generation != self.generation or not self.service._installed()):
                self._unbind()
            uid = self.app._bound_inbox_uid()
            if uid is None or target != "user:" + uid:
                return None
            if self.service is None:
                if generation is None or not (self.app.state_dir / "user-receiver.sqlite3").is_file():
                    return None
                service = None
                try:
                    service = compose_owner_receiver(self.app, lambda: verified_local_registry(self.app, generation))
                    if service.local_copy_permit(target) is None:
                        return None
                    self.listener = service.listen(self.session, self.keys, local_confirmations=True)
                except (HandoffError, OSError, sqlite3.Error):
                    return None
                finally:
                    if self.listener is None and service is not None and service._installed():
                        self.app._owner_device_installation = None
                self.service, self.generation = service, generation
            return self.service

    def policy(self, target):
        service = self.current(target)
        try:
            permit = service.local_copy_permit(target) if service else None
        except (OSError, sqlite3.Error):
            return None
        return permit.selection if permit else None

    def receipt(self, request):
        return self._resolve(request, receipt_only=True)

    def submit(self, request):
        return self._resolve(request, receipt_only=False)

    def _original(self, request, *, include_legacy):
        try:
            (self.app.state_dir / "user-push-attempts.sqlite3").stat()
        except FileNotFoundError:
            return None, None
        original, stored = self.sender.attempts.lookup(*operation_identity(request), include_legacy=include_legacy)
        return original, replace(UserDeliveryResult(**stored), duplicate=True) if stored else None

    def _resolve(self, request, *, receipt_only):
        target = request.owner
        uid = self.app._bound_inbox_uid()
        if self.closed or uid is None or target != "user:" + uid or read_login_generation(self.app.mobe_home) is None:
            return None
        if receipt_only:
            original, result = self._original(request, include_legacy=False)
            if original is None or result is not None:
                return result
        service = self.current(target)
        try:
            if service and service.local_copy_permit(target):
                return self.sender.deliver(service._cell(), service.receiver.registry, request,
                                           local_confirmations=True, receipt_only=receipt_only)
        except (HandoffError, OSError, sqlite3.Error):
            pass
        original, result = self._original(request, include_legacy=not receipt_only)
        if original is not None and result is None:
            return UserDeliveryResult(request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN)
        return result
