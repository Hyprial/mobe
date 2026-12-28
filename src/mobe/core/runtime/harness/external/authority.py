"""One launch, one authenticated caller. This gate runs on the connector's IPC thread."""

from collections.abc import Callable
from threading import RLock
from time import monotonic

from .protocol import Binding, Call, PROTOCOL, REQUIRED
from .session import LEASE_SECONDS, RENEW_SECONDS, Session

Current = Callable[[], tuple[Binding, str, str] | None]


class Authority:
    def __init__(self, *, current: Current, clock: Callable[[], float] = monotonic):
        self._current = current
        self._clock = clock
        self._owner: Session | None = None
        self._retired = False
        self._lock = RLock()

    def connect(self, execution: str, protocol: str, capabilities: frozenset[str]) -> Session:
        if protocol != PROTOCOL or not REQUIRED.issubset(capabilities):
            raise PermissionError("Unsupported host")
        context = self._current()
        if not context:
            raise PermissionError("Unverified launch")
        binding, launch, epoch = context
        with self._lock:
            if self._retired or self._owner is not None:
                raise PermissionError("Member connection already assigned or revoked")
            self._owner = Session(binding, launch=launch, epoch=epoch, execution=execution)
            return self._owner

    def disconnect(self, session: Session):
        with self._lock:
            session.close()
            if self._owner is session:
                self._owner = None

    def revoke(self):
        with self._lock:
            self._retired = True
            if self._owner is not None:
                self.disconnect(self._owner)

    def online(self) -> bool:
        """A clock-only projection. Querying status must never contact the host."""
        with self._lock:
            if not self._owner:
                return False
            if self._owner.live(now=self._clock()):
                return True
            if self._owner.closed:
                self.disconnect(self._owner)
            return False

    def reachable(self):
        with self._lock:
            session = self._owner
        if session is None or not self.online():
            return False
        try:
            self.require_live(session)
            return True
        except PermissionError:
            return False

    def _require(self, session: Session, context):
        if self._owner is not session or context != (session.binding, session.launch, session.epoch):
            self.disconnect(session)
            raise PermissionError("Member launch or authorization changed")

    def require_live(self, session: Session):
        context = self._current()
        with self._lock:
            self._require(session, context)
            if not session.live(now=self._clock()):
                self.disconnect(session)
                raise PermissionError("Stale connection")

    def issue(self, session: Session, action: str, operation: str, params: dict) -> bytes:
        context = self._current()
        with self._lock:
            self._require(session, context)
            return session.challenge(action, operation, params, now=self._clock())

    def answer(self, session: Session, signature: bytes, invoke: Callable[[Call], object] | None = None):
        context = self._current()
        with self._lock:
            self._require(session, context)
            call = session.verify(signature, now=self._clock())
            if call.action == "close":
                self.disconnect(session)
                return {"connected": False}
            if call.action in {"open", "renew"}:
                return {"connected": True, "leaseSeconds": LEASE_SECONDS, "renewSeconds": RENEW_SECONDS}
            if invoke is None:
                raise PermissionError("Missing member operation")
            if call.action not in {"list", "preview", "result"}:
                return invoke(call)
        result = invoke(call)
        context = self._current()
        with self._lock:
            self._require(session, context)
            if not session.live(now=self._clock()):
                raise PermissionError("Stale result")
            return result
