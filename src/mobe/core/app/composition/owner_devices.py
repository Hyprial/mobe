"""Serve an installed receiving selection using this home's confirmed device identity."""

from dataclasses import replace
from functools import cached_property
import sqlite3
from threading import RLock

from mobe.core.app.composition.cell_delivery.approval import verified_local_registry
from mobe.core.app.composition.cell_delivery.owner import compose_owner_receiver
from mobe.core.app.composition.cell_delivery.peer import compose_selected_sender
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
        self.generation = self.service = self.listener = None

    @cached_property
    def sender(self):
        return compose_selected_sender(self.app, self.session, self.keys)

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

    def submit(self, request):
        target = request.owner
        uid = self.app._bound_inbox_uid()
        if self.closed or uid is None or target != "user:" + uid:
            return None
        service = self.current(target)
        try:
            if service and service.local_copy_permit(target):
                return self.sender.deliver(service._cell(), service.receiver.registry, request, local_confirmations=True)
        except (HandoffError, OSError, sqlite3.Error):
            pass
        if not (self.app.state_dir / "user-push-attempts.sqlite3").is_file():
            return None
        try:
            original, stored = self.sender.attempts.lookup(*operation_identity(request))
        except (OSError, sqlite3.Error):
            return UserDeliveryResult(request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN)
        if stored:
            return replace(UserDeliveryResult(**stored), duplicate=True)
        if original:
            return UserDeliveryResult(request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN)
        return None
