# Decision record (#2464, 2026-12-25; updated 2026-12-30 for A11-P single-shot):
# - A message for a member types one fixed line once hc reports the program idle (idle/done); no terminal screen is
#   read or parsed, and no local Timer, polling loop, or turn-count retry state machine is maintained.
# - "Owed" records per attached member that an arrival (or attach with pending mail) is waiting for its first
#   deliverable hc idle/done state and how to verify the durable inbox still has unread mail right before typing.
# - Before hc reports idle/done, the owed mark waits passively for the next hc transition into idle/done. On the first
#   actual ``terminal_send`` attempt for that arrival, the matching owed mark is consumed by identity right before the
#   call: success, ``AgentBlocked``, ``AgentNotReady`` (including unknown delivery), or ``AgentTerminalError`` never
#   re-sends a second RPC on subsequent idle/done transitions, while an in-flight newer arrival keeps its own owed mark.
# - Repeated idle heartbeats never re-trigger. Durable unread stays authoritative in the inbox until the Agent reads or
#   handles it via MCP/CLI, and a subsequent message arrival triggers a fresh single notice attempt.
# - A send can take some seconds, so each member dispatches on its own thread.
# - Only an arriving message starts a program that ended. Unread messages alone never do, and starts are bounded by
#   ``START_ADMISSION_WIDTH_DEFAULT``.
# - The line has no character by which a shell would run or write something, and none that answers a question comes first.
"""One notice per member when a message has arrived."""

from threading import BoundedSemaphore, Lock, Thread

from mobe.core.runtime.ports import AgentActivity, AgentBlocked, AgentNotReady, AgentTerminalError
from mobe.kernel import START_ADMISSION_WIDTH_DEFAULT

NOTICE = "[mobe] 有新消息。用 harness_read 读，harness_reply 或 harness_ack 处理"


class AgentNotices:
    """``pending(address)`` reads the inbox; ``start(address)`` starts a member whose program ended by itself.

    ``refused(address, text)`` shows what hc said.  ``unread(address)`` says whether a message was not read yet; unlike
    ``pending`` it is false once the Agent has read it.
    """

    def __init__(self, terminals, *, pending, unread, start, changed, refused):
        self._open, self._pending, self._start, self._changed = terminals, pending, start, changed
        self._refused, self._unread = refused, unread
        self._terminals = None
        self._lock = Lock()
        self._members = {}
        self._owed = {}
        self._busy = set()
        self._again = set()
        self._idle = set()
        self._starts = BoundedSemaphore(START_ADMISSION_WIDTH_DEFAULT)

    def attach(self, address, terminal, harness=None, *, dispatch=lambda send: send()):
        """Watch a running member, and tell it once about messages that already wait."""
        del harness
        with self._lock:
            first, self._terminals = self._terminals is None, self._terminals or self._open()
            self._members[address] = (terminal, dispatch)
            self._owed.pop(address, None)
        if first:
            self._terminals.subscribe(self._reported)
        with self._lock:
            if self._terminals.state(terminal.key).activity is AgentActivity.IDLE:
                self._idle.add(address)
            else:
                self._idle.discard(address)
        if self._pending(address):
            self._arrived(address, self._pending)

    def detach(self, address, terminal):
        with self._lock:
            if self._members.get(address, (None,))[0] == terminal:
                del self._members[address]
                self._owed.pop(address, None)
                self._idle.discard(address)
                self._again.discard(address)

    def arrived(self, address, *, pending=False):
        self._arrived(address, self._pending if pending else self._unread)

    def _arrived(self, address, waits):
        with self._lock:
            if address in self._members:
                self._owed[address] = (waits,)
            self._work(address)

    def _reported(self, key, state):
        with self._lock:
            addresses = [address for address, (terminal, _) in self._members.items() if terminal.key == key]
            if state.activity is AgentActivity.IDLE:
                for address in self._owed.keys() & (set(addresses) - self._idle):
                    self._work(address)
                self._idle.update(addresses)
            else:
                self._idle.difference_update(addresses)
        for address in addresses:
            self._changed(address)

    def _work(self, address):
        if address in self._busy:
            self._again.add(address)
            return
        self._busy.add(address)
        Thread(target=self._run, args=(address,), name="agent-notice", daemon=True).start()

    def _run(self, address):
        """One try. What came in meanwhile gets the next one, also when this one fails or the program has ended."""
        try:
            with self._lock:
                self._again.discard(address)
                member, owed = self._members.get(address), self._owed.get(address)
            if member is None:
                with self._starts:
                    self._start(address)
            elif owed is not None:
                self._send(address, *member, owed, *owed)
        finally:
            with self._lock:
                self._busy.discard(address)
                if address in self._again:
                    self._work(address)

    def _consume(self, address, owed):
        with self._lock:
            if self._owed.get(address) is owed:
                del self._owed[address]

    def _send(self, address, terminal, dispatch, owed, waits):
        """Wait for hc idle, then consume *owed* by identity on the single notice attempt."""
        if self._terminals.state(terminal.key).activity is not AgentActivity.IDLE:
            return
        if not waits(address):
            self._consume(address, owed)
            return
        self._consume(address, owed)
        try:
            dispatch(lambda: self._terminals.notice(terminal.key, NOTICE, ref=terminal.ref))
        except (AgentBlocked, AgentNotReady):
            return
        except AgentTerminalError as error:
            self._refused(address, str(error))


__all__ = ["NOTICE", "AgentNotices"]
