"""Coalesced, fixed prompts. An uncertain send never replays on its own."""

from threading import Event, Lock, Thread, Timer

from mobe.core.runtime.ports import external_wire as wire


class Prompts:
    def __init__(self, *, active, status, needed, client, observation):
        self._active = active
        self._status = status
        self._needed = needed
        self._client = client
        self._observation = observation
        self._guard = Lock()
        self._pending = set()
        self._generation = 0
        self._closed = Event()
        self._sending = None
        self._running = False

    def hint(self, delivery_id):
        with self._guard:
            if self._closed.is_set():
                return
            if len(self._pending) < 128:
                self._pending.add(delivery_id)
            if not self._running:
                self._running = True
                Thread(target=self._check, name="member-inbox-hint", daemon=True).start()

    def cancel(self):
        with self._guard:
            self._generation += 1
            self._pending.clear()
            if self._sending is not None:
                self._sending.close()

    def close(self):
        self._closed.set()
        self.cancel()

    def _check(self):
        while True:
            with self._guard:
                if not self._pending or self._closed.is_set():
                    self._running = False
                    return
                batch, generation = self._pending, self._generation
                self._pending = set()
            try:
                self._submit(batch, generation)
            except Exception:
                continue

    def _submit(self, batch, generation):
        if not self._active() or not self._needed(batch):
            return
        while not self._closed.is_set():
            status = self._status()
            if status and status[0] == "idle":
                break
            if self._closed.wait(.25) or self._generation != generation or not self._active():
                return
        if self._closed.is_set():
            return
        client = self._client()
        stop = Timer(wire.LEASE_SECONDS, client.close)
        stop.daemon = True
        try:
            with self._guard:
                if self._closed.is_set() or self._generation != generation:
                    return
                self._sending = client
            stop.start()
            if client.hello().core.id != self._observation.core_id:
                return
            if not self._active() or not self._needed(batch):
                return
            status = self._status()
            if status and status[0] == "idle" and self._generation == generation:
                client.terminal_send(self._observation.ref, wire.PROMPT)
        finally:
            stop.cancel()
            client.close()
            with self._guard:
                self._sending = None
