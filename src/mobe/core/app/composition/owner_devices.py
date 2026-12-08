"""Serve an installed receiving selection using this home's confirmed device identity."""

import sqlite3
from threading import RLock

from mobe.core.app.composition.cell_delivery.approval import verified_local_registry
from mobe.core.app.composition.cell_delivery.owner import compose_owner_receiver
from mobe.core.runtime.ports.interface import HandoffError
from mobe.identity import read_login_generation


class ServingOwnerDevices:
    """Bind a signed device listener to a specific serving login generation."""

    def __init__(self, app, session, keys):
        self.app = app
        self.session = session
        self.keys = keys
        self.lock = RLock()
        self.closed = False
        self.generation = self.service = self.listener = None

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
