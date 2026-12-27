# Decision record (#2464, 2026-12-25):
# - A message for a member types one fixed line, and only into the empty input box of an idle program (#2827). A program
#   that works, waits for a person, stopped with an error or has no state gets nothing. So a message that arrives during
#   a turn is announced when the turn ends, unless the Agent has read it by then.
# - Only programs in RECORDED_PROGRAMS get a line, because how they draw an empty box was recorded from the real program.
#   Limit: agy is not in it, since its screens need a sign-in. Nothing is typed there and its screen is not looked at; the
#   message stays unread and is shown as such. The program is the harness that mobe started, not what the screen says.
# - "Owed" says per member that a line is due and how to see that it no longer is. That is checked right before typing.
#   Each arrival makes a new one, so an earlier line that is still on its way cannot settle it.
# - Every change to idle tries again; a heartbeat repeats the old state and does not. A user who clears a draft changes
#   no state, so an idle program is also looked at again _LATER_LOOKS times, each time after twice the wait; then only a
#   change to idle or a message does. The message itself stays unread. Any other refusal of hc is logged in hc's words,
#   and nothing more is typed until a new message.
# - A send can take some seconds, so each member has its own thread.
# - Only an arriving message starts a program that ended. Unread messages alone never do, so a program that fails at
#   its start is not started again and again.
# - Starts wait for each other at the width the daemon already uses, because a start beyond its queue is refused.
# - A typed line is no proof that the message was read: the tools may be missing in that turn, or the model may fail.
#   When a turn ends and nobody has read the message, the line is typed again, at most _MORE_LINES times until another
#   message arrives. A message that was read but not answered gets no further line: the Agent may keep it on purpose.
# - The end of a turn is hc's "working" followed by another report. A program that never reports "working" gets one line.
# - The line has no character by which a shell would run or write something, and none that answers a question comes first.
"""One notice per member when a message has arrived."""

from threading import BoundedSemaphore, Lock, Thread, Timer

from mobe.core.runtime.ports import AgentActivity, AgentBlocked, AgentNotReady, AgentTerminalError
from mobe.kernel import START_ADMISSION_WIDTH_DEFAULT

NOTICE = "[mobe] 有新消息。用 harness_read 读，harness_reply 或 harness_ack 处理"
RECORDED_PROGRAMS = ("claude", "codex", "pi")
_LATER_SECONDS = 6.0
_LATER_LOOKS = 5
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
        self._programs = {}
        self._owed = {}
        self._busy = set()
        self._again = set()
        self._delayed = set()
        self._looks = {}
        self._lines = {}
        self._worked = set()
        self._idle = set()
        self._starts = BoundedSemaphore(START_ADMISSION_WIDTH_DEFAULT)

    def attach(self, address, terminal, harness):
        """Watch a running member, and tell it once about messages that already wait."""
        with self._lock:
            first, self._terminals = self._terminals is None, self._terminals or self._open()
            self._members[address] = terminal
            self._programs[address] = harness
        if first:
            self._terminals.subscribe(self._reported)
        with self._lock:
            if self._terminals.state(terminal.key).activity is AgentActivity.IDLE:
                self._idle.add(address)
        if self._pending(address):
            self._arrived(address, self._pending)

    def detach(self, address, terminal):
        with self._lock:
            if self._members.get(address) == terminal:
                del self._members[address]
                self._owed.pop(address, None)
                self._lines.pop(address, None)
                self._idle.discard(address)
                self._again.discard(address)

    def arrived(self, address, *, pending=False):
        self._arrived(address, self._pending if pending else self._unread)

    def _arrived(self, address, waits):
        with self._lock:
            self._lines.pop(address, None)
            self._looks.pop(address, None)
            if address in self._members:
                self._owed[address] = (waits,)
            self._work(address)

    def _reported(self, key, state):
        with self._lock:
            addresses = [address for address, terminal in self._members.items() if terminal.key == key]
            if state.activity is AgentActivity.WORKING:
                self._worked.update(addresses)
            elif state.activity in _REPORTED:
                for address in self._worked.intersection(addresses):
                    self._worked.discard(address)
                    if 0 < self._lines.get(address, 0) <= _MORE_LINES:
                        self._owed[address] = (self._unread,)
            if state.activity is AgentActivity.IDLE:
                for address in self._owed.keys() & (set(addresses) - self._idle):
                    self._looks.pop(address, None)
                    self._work(address)
                self._idle.update(addresses)
            else:
                self._idle.difference_update(addresses)
        for address in addresses:
            self._changed(address)

    def _later(self, address):
        with self._lock:
            self._delayed.discard(address)
            if address in self._owed:
                self._work(address)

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
                terminal, owed = self._members.get(address), self._owed.get(address)
            if terminal is None:
                with self._starts:
                    self._start(address)
            elif owed is not None and self._send(address, terminal, *owed):
                with self._lock:
                    if self._owed.get(address) is owed:
                        del self._owed[address]
        finally:
            with self._lock:
                self._busy.discard(address)
                if address in self._again:
                    self._work(address)

    def _send(self, address, terminal, waits):
        """Whether this line is no longer owed."""
        if self._programs[address] not in RECORDED_PROGRAMS:
            return True
        if self._terminals.state(terminal.key).activity is not AgentActivity.IDLE:
            return False
        if not waits(address):
            return True
        with self._lock:
            self._worked.discard(address)
            lines = self._lines.get(address, 0)
            self._lines[address] = lines + 1
        try:
            self._terminals.notice(terminal.key, NOTICE, ref=terminal.ref)
        except (AgentBlocked, AgentNotReady) as error:
            with self._lock:
                if address in self._lines:
                    self._lines[address] = lines
                looks = self._looks.get(address, 0)
                if isinstance(error, AgentBlocked) or address in self._delayed or looks >= _LATER_LOOKS:
                    return False
                self._delayed.add(address)
                self._looks[address] = looks + 1
            timer = Timer(_LATER_SECONDS * 2 ** looks, self._later, (address,))
            timer.daemon = True
            timer.start()
            return False
        except AgentTerminalError as error:
            with self._lock:
                if address in self._lines:
                    self._lines[address] = _MORE_LINES + 1
                    self._owed.pop(address, None)
            self._refused(address, str(error))
        return True


__all__ = ["NOTICE", "AgentNotices"]
