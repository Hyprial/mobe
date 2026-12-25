# Decision record (#2464, 2026-12-25):
# - A message for a member types one fixed line, whatever the program is doing. The Agent reads the inbox itself.
# - "Owed" is one flag per member. It stays set while the program waits for a person or is not ready for text, and the
#   next state hc reports tries again. A program that is not ready may report nothing more, so it also gets one later
#   try. Any other refusal of hc is logged in hc's words and ends the matter.
# - Nothing is typed before hc's first state report: some programs ask whether to trust the folder and report nothing
#   meanwhile, and the Enter would answer that.
# - A message that arrives while a line is on its way needs no second one, because the line makes the Agent read all.
# - A send can wait for as long as a person has unsent text in the program, so each member has its own thread.
# - Only an arriving message starts a program that ended. Unread messages alone never do, so a program that fails at
#   its start is not started again and again.
# - Starts wait for each other at the width the daemon already uses, because a start beyond its queue is refused.
# - A typed line is no proof that the message was read: the tools may be missing in that turn, or the model may fail.
#   When a turn ends and nobody has read the message, the line is typed again, at most _MORE_LINES times until another
#   message arrives. A message that was read but not answered gets no further line: the Agent may keep it on purpose.
# - The end of a turn is hc's "working" followed by another report. A program that never reports "working" gets one line.
# - The line has no character that a shell would act on.
"""One notice per member when a message has arrived."""

from threading import BoundedSemaphore, Lock, Thread, Timer

from mobe.core.runtime.ports import AgentActivity, AgentBlocked, AgentNotReady, AgentTerminalError
from mobe.kernel import START_ADMISSION_WIDTH_DEFAULT

NOTICE = (
    "A Harness Network message has arrived. Call harness_read, answer each request with harness_reply, "
    "and call harness_ack for each message that needs no reply."
)
_LATER_SECONDS = 6.0
_MORE_LINES = 2
_REPORTED = (AgentActivity.IDLE, AgentActivity.WORKING, AgentActivity.ERROR)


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
        self._owed = set()
        self._busy = set()
        self._again = set()
        self._delayed = set()
        self._lines = {}
        self._worked = set()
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
                self._delayed.discard(address)
                self._lines.pop(address, None)

    def arrived(self, address):
        with self._lock:
            self._lines.pop(address, None)
            if address in self._members:
                self._owed.add(address)
            self._work(address)

    def _reported(self, key, state):
        with self._lock:
            addresses = [address for address, terminal in self._members.items() if terminal.key == key]
            if state.activity in _REPORTED:
                for address in self._owed.intersection(addresses):
                    self._work(address)
            ended = ()
            if state.activity is AgentActivity.WORKING:
                self._worked.update(addresses)
            elif state.activity in _REPORTED:
                ended = [address for address in self._worked.intersection(addresses)
                         if 0 < self._lines.get(address, 0) <= _MORE_LINES]
                self._worked.difference_update(addresses)
        for address in ended:
            Thread(target=self._after_a_turn, args=(address, key), name="agent-notice", daemon=True).start()
        for address in addresses:
            self._changed(address)

    def _after_a_turn(self, address, key):
        if not self._unread(address):
            return
        with self._lock:
            terminal = self._members.get(address)
            if terminal is not None and terminal.key == key and self._lines.get(address):
                self._owed.add(address)
                self._work(address)

    def _later(self, address):
        with self._lock:
            if address in self._owed:
                self._work(address)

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
            done = terminal is not None and self._send(address, terminal.key)
            with self._lock:
                if done and self._members.get(address) == terminal:
                    self._owed.discard(address)
                    self._delayed.discard(address)
                if address not in self._owed or address not in self._again:
                    self._busy.discard(address)
                    return

    def _send(self, address, key):
        """Whether nothing is owed any more."""
        try:
            if self._terminals.state(key).activity not in _REPORTED:
                return False
            with self._lock:
                self._worked.discard(address)
            self._terminals.notice(key, NOTICE)
            with self._lock:
                self._lines[address] = self._lines.get(address, 0) + 1
        except AgentBlocked:
            return False
        except AgentNotReady:
            with self._lock:
                first = address not in self._delayed
                self._delayed.add(address)
            if first:
                timer = Timer(_LATER_SECONDS, self._later, (address,))
                timer.daemon = True
                timer.start()
            return False
        except AgentTerminalError as error:
            self._refused(address, str(error))
        return True


__all__ = ["NOTICE", "AgentNotices"]
