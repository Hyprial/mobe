"""One daemon listener per confirmed hc member. The program has no worker credential."""

from base64 import b64decode, b64encode
from contextlib import suppress
from pathlib import Path
import stat
from threading import Event, Thread
from time import monotonic

from mobe.core.runtime.harness import ExternalAuthority
from mobe.core.runtime.ports import TerminalEvidence, external_wire as wire
from mobe.kernel import (
    DaemonRequestError, ProcessFileLock, listen_local_ipc, secure_private_directory,
)


def _start(authority, frame):
    if frame.keys() != {"action", "operation", "params", "execution", "protocol", "capabilities"}:
        raise ValueError("Not a handshake")
    caps = frame.pop("capabilities")
    if (frame["action"] != "open" or type(caps) is not list or len(caps) > 32
            or not all(type(k) is str and 0 < len(k) < 64 for k in caps)):
        raise ValueError("Unsupported handshake")
    return authority.connect(frame.pop("execution"), frame.pop("protocol"), frozenset(caps))


def _exchange(authority, session, stream, frame, invoke):
    if frame.keys() != {"action", "operation", "params"}:
        raise PermissionError("Invalid request")
    data = authority.issue(session, frame["action"], frame["operation"], frame["params"])
    wire.send(stream, {"kind": "challenge", "data": b64encode(data).decode()})
    proof = wire.receive(stream, timeout=wire.PROOF_SECONDS, ready=lambda: not session.closed)
    if proof.keys() != {"signature"} or type(proof["signature"]) is not str or len(proof["signature"]) != 88:
        raise PermissionError("Bad proof")
    signature = b64decode(proof["signature"], validate=True)

    def check():
        if stream.peer_disconnected():
            raise PermissionError("Disconnected")
        authority.require_live(session)

    if stream.peer_disconnected():
        raise EOFError
    result = authority.answer(session, signature, lambda call: invoke(call, check))
    wire.send(stream, {"kind": "result", "result": result})


class MemberRelay:
    def __init__(self, path, *, current, observed, terminal, invoke, clock=monotonic, lost=lambda: None):
        self.path = Path(path)
        self.observed = observed
        self._current, self._terminal, self._invoke = current, terminal, invoke
        self._lost = lost
        self._authority = ExternalAuthority(current=current, clock=clock)
        self._closed = Event()
        self._lock = ProcessFileLock(self.path.with_suffix(".lock"))
        self._server = None
        self._thread = None

    def start(self):
        if self._closed.is_set() or self._server or not self._current():
            raise PermissionError("No current communication launch")
        secure_private_directory(self.path.parent)
        self._lock.acquire(0)
        try:
            if self.path.is_symlink() or (
                self.path.exists() and not stat.S_ISSOCK(self.path.lstat().st_mode)
            ):
                raise ValueError("Invalid member endpoint")
            self._server = listen_local_ipc(self.path, backlog=2)
            self._server.settimeout(.15)
            self._thread = Thread(target=self._serve, name="member-communication", daemon=True)
            self._thread.start()
        except BaseException:
            if self._server:
                self._server.close()
            self._lock.release()
            raise

    def online(self):
        return not self._closed.is_set() and self._authority.online()

    def reachable(self):
        return not self._closed.is_set() and self._authority.reachable()

    def authorized_peer(self, peer):
        receipt = self.observed
        if not wire.local_user(peer) or not peer.pid or peer.pid != receipt.process_pid:
            return False
        return (receipt.evidence is TerminalEvidence.LIVE
                and all((receipt.ref, receipt.core_id, receipt.launch_id, receipt.spec_digest))
                and self._terminal() == receipt)

    def _serve(self):
        while not self._closed.is_set():
            try:
                stream, peer = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with stream:
                try:
                    if not self.authorized_peer(peer):
                        continue
                    self._connection(stream)
                    continue
                except (ConnectionError, EOFError, TimeoutError):
                    continue
                except (PermissionError, RecursionError, ValueError):
                    code = "DENIED"
                except DaemonRequestError:
                    code = "REFUSED"
                except Exception:
                    code = "UNKNOWN"
                with suppress(OSError):
                    wire.send(stream, {"kind": "error", "code": code})

    def _connection(self, stream):
        gate = self._authority
        first = wire.receive(stream, timeout=wire.PROOF_SECONDS, ready=lambda: not self._closed.is_set())
        session = _start(gate, first)
        try:
            _exchange(gate, session, stream, first, self._invoke)
            while self.online():
                request = wire.receive(stream, timeout=wire.LEASE_SECONDS, ready=self.online)
                _exchange(gate, session, stream, request, self._invoke)
        finally:
            gate.disconnect(session)
            self._lost()

    def close(self):
        if self._closed.is_set():
            return
        self._closed.set()
        self._authority.revoke()
        if self._server:
            self._server.close()
            self._lock.release()
