"""End a program the version before the update left running (#2473).

That version's Codex gave both terminals the address
``unix://.../hc/codex/<agent>/<member>/<launch>/app.sock`` and kept its files in that launch
folder; nothing writes them now.  ``end_all`` runs at each daemon start before the restore
round, and every start and restore calls ``end_old_codex`` too.  It stops the old terminals
through hc; ``agent.list`` shows the result as ``oldPrograms`` until the daemon restarts.

Claude and Pi are ended too, by the live member terminal's launch folder: a Claude folder
whose ``mcp.json`` names ``claude-channel`` without ``agent-channel`` and a Pi folder with
``carrier.json`` are old, the current ones name ``agent-channel`` and have no ``carrier.json``,
and anything else is left running as ``unknown``.  With several live rows for one member, an
unrecognized row is left running and skipped while old rows still end; a stop that cannot be
confirmed is ``not-ended``, otherwise ``unknown`` for an unrecognized row, otherwise ``ended``.
The old Claude fails with Errno 2 when its relay is gone and the old Pi never reports the state
hc needs to wake it.  A snapshot that cannot be read follows the current flow; if that
occasionally adopts an old program, stop and start it.

The process list decides what still runs, whatever hc or an earlier daemon remembers.  Only this
user's processes count, by the complete resolved address as one argument (followed by a space or
the end of the line).  Nothing is remembered between two looks, each look needs the address, and
mobe sends no signal.  A Codex attached by hand to that address counts too: mobe does not stop it
(it is not in hc), and no new one starts until it is closed.  Command lines are never logged or
shown.  A list or line that cannot be read or understood is not confirmed, never nothing there.

Limits: a ``ps`` call may take 5 seconds; per member at most two calls may each take 5 seconds
beyond ``GONE_SECONDS``, plus the time hc takes to answer; the wait for the lock has no limit
of its own; ``end_all`` begins no further member after ``_ALL_SECONDS``; a system without ``ps``
counts as not confirmed.  On Windows there is no ``ps``; there, and only there, hc's record decides
as far as it can: no such terminal in hc means gone.  Not tested.  No path of this file ever sends
a signal; whoever adds one must first compare process number and birth time again.
"""

from contextlib import suppress
import os
import subprocess
from threading import Lock
from time import monotonic

from mobe.core.runtime.ports import MemberTerminalKey, TerminalEvidence
from mobe.kernel import current_uid, hc_core_socket_path

from .client import HcTransportError

GONE_SECONDS = 5.0
_ALL_SECONDS = 15.0
NOT_CONFIRMED = ("The program from before the update could not be confirmed as ended, so no new one was started. "
                 "The messages are kept. Try again; if that does not help, restart the computer.")
_one_at_a_time = Lock()
_preserved_lock = Lock()


def _publish_preserved_unknown(app, who, found):
    with _preserved_lock:
        by_member = dict(app.__dict__.get("_preserved_unknown_by_member", {}))
        pins = frozenset(found)
        if pins:
            by_member[who] = pins
        else:
            by_member.pop(who, None)
        app._preserved_unknown_by_member = by_member
        app._preserved_unknown_terminals = frozenset().union(*by_member.values()) if by_member else frozenset()


def end_all(app):
    until = monotonic() + _ALL_SECONDS
    for folder in sorted((app.state_dir / "hc" / "codex").glob("*/*")):
        if monotonic() < until and not app.stop_event.is_set():
            end_old_codex(app, folder.parent.name, folder.name)


def end_old_codex(app, agent_id, member, harness="codex"):
    """Whether no program of the earlier version is left for this member; ends one that is."""
    from .members import member_supervisor

    who, saved = (agent_id, member), app.state_dir / "hc" / "codex" / agent_id / member
    results = app.__dict__.setdefault("_old_codex", {})
    if harness in ("claude", "pi"):
        return _end_old_member(app, member_supervisor(app), who, harness, results)
    try:
        launches = {item.name for item in saved.iterdir() if item.is_dir()} if saved.is_dir() else set()
    except OSError:
        results[who] = "not-ended"
        return False
    if not launches:
        results.pop(who, None)
        return True
    with _one_at_a_time:
        pipe = str(hc_core_socket_path(app.mobe_home)).lower().startswith("\\\\.\\pipe\\")
        running = None if pipe else _running(saved, launches)
        if not pipe and running is not True:
            results[who] = "not-ended" if running is None else ("ended" if results.get(who) else None)
            return running is False
        host = member_supervisor(app)
        rows = _rows(host, who, launches)
        if pipe and rows == []:
            results[who] = "ended" if results.get(who) else None
            return True
        for row in rows or ():
            with suppress(OSError, RuntimeError, HcTransportError):
                host.stop_member_terminal(row)
        until = monotonic() + GONE_SECONDS
        while True:
            now = _rows(host, who, launches) if pipe else (None if monotonic() >= until else _running(saved, launches))
            if now is not None and not now:
                results[who] = "ended"
                return True
            if now is None or monotonic() >= until or app.stop_event.wait(0.05):
                results[who] = "not-ended"
                return False


def _end_old_member(app, host, who, harness, results):
    snapshot = None
    with suppress(OSError, ValueError, HcTransportError):
        snapshot = host.member_snapshot(MemberTerminalKey(who[0], who[1], "tui"))
    if snapshot is None:
        return True
    found_unknown = set()
    old_rows = []
    saw_unknown = False
    for row in [r for r in snapshot if r.evidence is TerminalEvidence.LIVE]:
        folder = app.state_dir / f"{harness}-member-{row.launch_id}"
        old, new = (folder / "carrier.json").exists(), folder.is_dir()
        if harness == "claude":
            text = ""
            with suppress(OSError):
                text = (folder / "mcp.json").read_text(encoding="utf-8", errors="replace")
            old, new = ("claude-channel" in text and "agent-channel" not in text), "agent-channel" in text
        if not old and not new:
            saw_unknown = True
            if row.core_id and row.ref and row.launch_id:
                found_unknown.add((who[0], who[1], row.core_id, row.ref, row.launch_id))
            continue
        if old:
            old_rows.append(row)
    _publish_preserved_unknown(app, who, found_unknown)
    results[who] = "unknown" if saw_unknown else ("ended" if results.get(who) == "ended" else None)
    for row in old_rows:
        with suppress(OSError, RuntimeError, HcTransportError):
            host.stop_member_terminal(row)
        until = monotonic() + GONE_SECONDS
        while (now := _rows(host, who, {row.launch_id})) is None or now:
            if monotonic() >= until or app.stop_event.wait(0.05):
                results[who] = "not-ended"
                return False
        results[who] = "unknown" if saw_unknown else "ended"
    return True


def _running(saved, launches):
    """True if this user's process has a legacy address, False if none, None if not confirmable."""
    folder = saved.resolve()
    needles = tuple(f" unix://{folder / launch / 'app.sock'} " for launch in launches)
    try:
        listing = subprocess.run(
            ("ps", "-ww", "-axo", "uid=,pid=,command="), capture_output=True, encoding="utf-8",
            errors="surrogateescape", timeout=5, check=False, env={**os.environ, "LC_ALL": "C.UTF-8"})
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    if listing.returncode != 0:
        return None
    uid, found = current_uid(), False
    for parts in (line.split(None, 2) for line in listing.stdout.split("\n") if line.strip()):
        if len(parts) < 3:
            return None
        try:
            line_uid = int(parts[0])
            int(parts[1])
        except ValueError:
            return None
        if line_uid != uid:
            continue
        command = f" {parts[2]} "
        if any(needle in command for needle in needles):
            found = True
        elif not str(folder).isascii() and " unix://" in command and any(
                f"/{launch}/app.sock " in command for launch in launches):
            return None
    return found


def _rows(host, who, launches):
    """The old terminals hc can stop; None when its answer is not clear."""
    try:
        rows = host.member_roles_snapshot([MemberTerminalKey(who[0], who[1], role) for role in ("tui", "app-server")])
    except (OSError, ValueError, HcTransportError):
        return None
    old = None if rows is None else [row for row in rows if row.launch_id in launches]
    return None if old is None or any(row.evidence is TerminalEvidence.UNKNOWN for row in old) else [
        row for row in old if row.evidence is not TerminalEvidence.PROGRAM_ENDED]
