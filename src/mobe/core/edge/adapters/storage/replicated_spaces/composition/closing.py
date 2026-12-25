"""Close every resource of an OrgFS runtime, also after one of the steps failed.

Every failed step is logged and the first one is raised at the end. From the first failure on, and for
a whole repeated close, all waits share ``AFTER_FAILURE_SECONDS``. The limit covers waits, not a call
that blocks by itself. A space store that is closed under a late writer refuses its next write; a write
already in progress has its own file handle and ends, or is repaired by the next open.
"""

from collections.abc import Callable
import time

from mobe.core.edge.adapters.storage.replicated_spaces.projection.checkout_authority import CheckoutAuthority


CLOSE_TIMEOUT_SECONDS = 5.0
AFTER_FAILURE_SECONDS = 1.0
REGISTRATION_SECONDS = 1.0
_REGISTRATION_WRITES = 2


class _Steps:
    def __init__(self, log: Callable[..., None], *, repeated: bool) -> None:
        self._log = log
        self.error: Exception | None = None
        self._deadline = time.monotonic() + AFTER_FAILURE_SECONDS if repeated else None

    def limit(self) -> float:
        if self._deadline is None:
            return CLOSE_TIMEOUT_SECONDS
        return max(0.0, self._deadline - time.monotonic())

    def run(self, operation: Callable[[float], object], failure: str) -> bool:
        try:
            if operation(self.limit()) is False:
                raise TimeoutError(failure)
        except Exception as error:
            self._log("warn", "orgfs.close.step-failed", step=failure, detail=str(error))
            if self.error is None:
                self.error = error
            if self._deadline is None:
                self._deadline = time.monotonic() + AFTER_FAILURE_SECONDS
            return False
        return True


class RuntimeClosing:
    _close_failed = False

    def close(self) -> None:
        with self._close_lock:
            with self._resource_lock:
                if self._closed:
                    return
                self._closing = True
            self._closed_event.set()
            steps = _Steps(self._log, repeated=self._close_failed)
            self._close_steps(steps)
            if steps.error is not None:
                self._close_failed = True
                raise steps.error
            with self._resource_lock:
                self._closed = True

    def _close_steps(self, steps: _Steps) -> None:
        for name in ("_stop_rebuild_complete", "_stop_supplier_online"):
            steps.run(lambda _limit, name=name: self._close_attribute(name, "__call__"), name)
        with self._resource_lock:
            creations = tuple(self._mesh_creations.values())
        steps.run(lambda limit: self._await_creations(creations, limit), "orgfs sync creation did not drain")
        steps.run(lambda limit: self._close_lifecycle(timeout=limit), "orgfs directory lifecycle did not drain")
        with self._checkout_lock:
            self._checkout_closing = True
            self._checkout_idle.notify_all()
            checkouts = tuple(self._checkouts.items())
        for key, checkout in checkouts:
            if not isinstance(checkout, CheckoutAuthority) or steps.run(
                lambda limit, checkout=checkout: checkout.close(timeout=limit), "orgfs checkout I/O did not drain"
            ):
                with self._checkout_lock:
                    self._checkouts.pop(key, None)
        steps.run(self._announce_window.close_window, "orgfs announce did not drain")
        steps.run(lambda _limit: self._withdraw_announcement(), "orgfs announcement was not withdrawn")
        for name in ("_announce_registration", "_liveliness_registration"):
            steps.run(lambda _limit, name=name: self._close_attribute(name, "close"), name)
        steps.run(self._node_queries.close, "orgfs queries did not drain")
        steps.run(lambda limit: self._close_directory_ingress(timeout=limit), "orgfs directory effects did not drain")
        self._close_syncs(steps)
        steps.run(lambda limit: self.facade.close_effects(timeout=limit), "orgfs post-commit effects did not drain")
        with self._supplier_device_lock:
            self._supplier_device_indexes.clear()
        with self._pending_announces_lock:
            self._pending_announces.clear()
            self._lively_peers.clear()
        with self._resource_lock:
            self._session = None
        steps.run(self._close_blobs, "orgfs blob authority did not drain")
        steps.run(self._actor_hosts.shutdown, "orgfs actor host did not drain")
        for space_id in self.stores.snapshot_ids():
            store = self.stores.get(space_id)
            if store is None or steps.run(lambda _limit, store=store: store.close(), "orgfs store did not close"):
                self.stores.detach(space_id, expected=store)

    def _close_attribute(self, name: str, method: str) -> None:
        resource = getattr(self, name)
        if resource is not None:
            getattr(resource, method)()
            setattr(self, name, None)

    @staticmethod
    def _await_creations(creations: tuple, limit: float) -> bool:
        deadline = time.monotonic() + limit
        return all(creation.done.wait(max(0.0, deadline - time.monotonic())) for creation in creations)

    def _close_syncs(self, steps: _Steps) -> None:
        with self._resource_lock:
            syncs = tuple(self._meshes.items())
        spaces = tuple(space_id for space_id, _sync in syncs)
        steps.run(
            lambda limit: self.facade.drain_broadcasts(spaces, timeout=limit), "orgfs commit broadcasts did not drain",
        )
        for space_id, sync in reversed(syncs):
            if steps.run(lambda limit, sync=sync: self._close_sync(sync, limit), "orgfs sync did not drain"):
                self.facade.detach_sync(space_id)
                with self._resource_lock:
                    self._meshes.pop(space_id, None)

    @staticmethod
    def _close_sync(sync, limit: float) -> None:
        sync.close(timeout=limit)

    def _close_blobs(self, limit: float) -> bool:
        deadline = time.monotonic() + limit
        try:
            self._write_waiting_registrations(min(limit, REGISTRATION_SECONDS))
        except Exception as error:
            self._log("warn", "orgfs.space.registration-unfinished", detail=str(error))
        return self.blobs.close(timeout=max(0.0, deadline - time.monotonic()))

    def _write_waiting_registrations(self, limit: float) -> None:
        """Give new spaces their row in the list; a failure is logged, and the next start lists them again."""
        deadline, writes = time.monotonic() + limit, 0
        while True:
            self._register_spaces()
            with self.facade._lock:
                with self._resource_lock:
                    waiting = self._known_spaces.pending.difference(self._purging_spaces)
                write = self._known_spaces._write
            if not waiting:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0 or writes == _REGISTRATION_WRITES:
                break
            if write is None:
                time.sleep(min(0.005, remaining))
            elif write[1].done.wait(remaining):
                writes += 1
        self._log("warn", "orgfs.space.registration-unfinished", spaces=len(waiting))


__all__ = ["CLOSE_TIMEOUT_SECONDS", "RuntimeClosing"]
