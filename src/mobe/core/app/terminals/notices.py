# Decision record (#2464, 2026-12-25):
# - A message for a member types one fixed line, whatever the program is doing. The Agent reads the inbox itself.
# - "Owed" is one flag per member. A send that hc refused, for example because the program waits for a person, leaves it
#   set, and the next state hc reports tries again. There is no timer.
# - Nothing is typed before hc's first state report: some programs ask whether to trust the folder and report nothing
#   meanwhile, and the Enter would answer that.
# - A message that arrives while a line is on its way needs no second one, because the line makes the Agent read all.
# - A send can wait for as long as a person has unsent text in the program, so each member has its own thread.
# - Only an arriving message starts a program that ended. Unread messages alone never do, so a program that fails at
#   its start is not started again and again.
# - Starts wait for each other at the width the daemon already uses, because a start beyond its queue is refused.
# - The line has no character that a shell would act on.
"""One notice per member when a message has arrived."""

from threading import BoundedSemaphore, Lock, Thread

from mobe.core.runtime.ports import AgentActivity, AgentTerminalError
from mobe.kernel import START_ADMISSION_WIDTH_DEFAULT

NOTICE = (
    "A Harness Network message has arrived. Call harness_read, answer each request with harness_reply, "
    "and call harness_ack for each message that needs no reply."
)
_REPORTED = (AgentActivity.IDLE, AgentActivity.WORKING, AgentActivity.ERROR)


class AgentNotices:
    """``pending(address)`` reads the inbox; ``start(address)`` starts a member whose program ended by itself."""

    def __init__(self, terminals, *, pending, start, changed):
        self._open, self._pending, self._start, self._changed = terminals, pending, start, changed
        self._terminals = None
        self._lock = Lock()
        self._members = {}
        self._owed = set()
        self._busy = set()
        self._again = set()
        self._starts = BoundedSemaphore(START_ADMISSION_WIDTH_DEFAULT)

    def attach(self, address, terminal):
        """Watch a running member, and tell it once about messages that already wait."""
        with self._lock:
            first, self._terminals = self._terminals is None, self._terminals or self._open()
            self._members[address] = terminal
        if first:
            self._terminals.subscribe(self._reported)
        if self._pending(address):
            self.arrived(address)

    def detach(self, address, terminal):
        with self._lock:
            if self._members.get(address) == terminal:
                del self._members[address]
                self._owed.discard(address)

    def arrived(self, address):
        with self._lock:
            if address in self._members:
                self._owed.add(address)
            self._work(address)

    def _reported(self, key, state):
        with self._lock:
            addresses = [address for address, terminal in self._members.items() if terminal.key == key]
            if state.activity in _REPORTED:
                for address in self._owed.intersection(addresses):
                    self._work(address)
        for address in addresses:
            self._changed(address)

    def _work(self, address):
        if address in self._busy:
            self._again.add(address)
            return
        self._busy.add(address)
        Thread(target=self._run, args=(address,), name="agent-notice", daemon=True).start()

    def _run(self, address):
        while True:
            with self._lock:
                self._again.discard(address)
                terminal = self._members.get(address)
            if terminal is None:
                with self._starts:
                    self._start(address)
            sent = terminal is not None and self._send(terminal.key)
            with self._lock:
                if sent:
                    self._owed.discard(address)
                if address not in self._owed or address not in self._again:
                    self._busy.discard(address)
                    return

    def _send(self, key):
        try:
            if self._terminals.state(key).activity not in _REPORTED:
                return False
            self._terminals.notice(key, NOTICE)
            return True
        except AgentTerminalError:
            return False


__all__ = ["NOTICE", "AgentNotices"]
