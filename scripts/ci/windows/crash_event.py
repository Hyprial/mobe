"""Attribute one wave child's access violation from Application Error event 1000.

Decision (2026-12-16, tier 2 full suite).  Wave 5 run 1 of shards 0 and 2 ended
with 0xC0000005 from the pytest controller itself, and faulthandler named no
current thread: the fault was on a thread with no Python frame, so the stacks
the runner keeps cannot attribute it.  Windows Error Reporting writes one
Application Error event 1000 for such a process.  This helper reads that event
for exactly one child and keeps only three facts from it: the faulting module
basename, the module version, and the module-relative fault offset.

Matching is fail closed.  An event counts only when its provider is Application
Error, its id is 1000, it was logged inside the attempt window, its ProcessId is
the PID the launch call returned, its exception code is 0xC0000005, and its
process creation time falls inside the attempt window (so a reused PID from
another process does not match).  Exactly one such event, with no unreadable
event beside it, gives a matched record; anything else gives an UNKNOWN record
with one fixed reason.  When the module is "unknown" the event's offset is an
absolute address, so that case is UNKNOWN too and no offset is kept.

Privacy.  The raw event text never leaves parse_events: application name and
path, module path, report id, computer, user and the logging process are not
read into the result, a module path is cut to its basename, and every kept
field must match a strict shape or the record is UNKNOWN.  Query failures carry
no tool output or exception text.  is_valid_record accepts only the two shapes
this module emits (exact key sets, fixed code, reason from REASONS, strict field
patterns); the wave runner checks every record with it before keeping it.

The query is wevtutil qe on the Application log: read only, bounded by a
timeout, newest first, at most QUERY_LIMIT events.  A full page without a match
is UNKNOWN because the matching event may lie beyond it.  The helper retries an
empty result until the caller's budget runs out, since the event can be written
a moment after the process exit is observed.
"""

from __future__ import annotations

import re
import subprocess
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Callable

ACCESS_VIOLATION = 0xC0000005
ACCESS_VIOLATION_CODES = frozenset({ACCESS_VIOLATION, ACCESS_VIOLATION - (1 << 32)})
QUERY_LIMIT = 32
POLL_INTERVAL_SECONDS = 1.0
WINDOW_SLACK_SECONDS = 2.0
PROVIDER = "Application Error"
EVENT_ID = "1000"
FILETIME_EPOCH_OFFSET = 116444736000000000
POSITIONAL_FIELDS = (
    "AppName",
    "AppVersion",
    "AppTimeStamp",
    "ModuleName",
    "ModuleVersion",
    "ModuleTimeStamp",
    "ExceptionCode",
    "FaultingOffset",
    "ProcessId",
    "ProcessCreationTime",
)
KEPT_FIELDS = frozenset(
    {
        "ModuleName",
        "ModuleVersion",
        "ExceptionCode",
        "FaultingOffset",
        "ProcessId",
        "ProcessCreationTime",
    }
)
_HEX = re.compile(r"(?:0[xX])?([0-9a-fA-F]{1,16})")
_PREFIXED_HEX = re.compile(r"0[xX]([0-9a-fA-F]{1,16})")
_MODULE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}")
_VERSION = re.compile(r"\d{1,5}(?:\.\d{1,5}){0,3}")
_SYSTEM_TIME = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?Z")
_DECLARATION = re.compile(r"<\?xml[^>]*\?>")
_RECORD_OFFSET = re.compile(r"0x[0-9a-f]{1,16}")
CODE_TEXT = f"0x{ACCESS_VIOLATION:08x}"
REASONS = frozenset(
    {
        "ambiguous-events",
        "internal-error",
        "no-matching-event",
        "no-pid",
        "no-time-budget",
        "no-window",
        "query-failed",
        "query-timeout",
        "truncated",
        "unknown-module",
        "unparseable-event",
        "unparseable-output",
        "unsafe-field",
    }
)

QueryRunner = Callable[[str, float], bytes]


class QueryFailed(Exception):
    pass


class QueryTimeout(QueryFailed):
    pass


def is_access_violation(code: int | None) -> bool:
    return isinstance(code, int) and code in ACCESS_VIOLATION_CODES


def _xpath_time(wall: float) -> str:
    moment = datetime.fromtimestamp(wall, timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def build_query(first_wall: float, last_wall: float) -> str:
    return (
        f"*[System[Provider[@Name='{PROVIDER}'] and (EventID={EVENT_ID}) and "
        f"TimeCreated[@SystemTime>='{_xpath_time(first_wall)}' and "
        f"@SystemTime<='{_xpath_time(last_wall)}']]]"
    )


def run_wevtutil(query: str, timeout: float) -> bytes:
    argv = ["wevtutil", "qe", "Application", f"/q:{query}", "/f:xml", "/rd:true", f"/c:{QUERY_LIMIT}"]
    try:
        completed = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise QueryTimeout() from None
    except OSError:
        raise QueryFailed() from None
    if completed.returncode != 0:
        raise QueryFailed()
    return completed.stdout


def _decode(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in raw[:256]:
        text = raw.decode("utf-16", errors="replace")
    else:
        text = raw.decode("utf-8", errors="replace")
    return _DECLARATION.sub("", text.lstrip("﻿"))


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(element: ET.Element, name: str) -> ET.Element | None:
    for item in element:
        if _local(item.tag) == name:
            return item
    return None


def parse_events(raw: bytes) -> list[dict[str, str] | None]:
    """Return one entry per event: kept fields only, or None when unreadable."""
    root = ET.fromstring(f"<Events>{_decode(raw)}</Events>")
    events: list[dict[str, str] | None] = []
    for event in root:
        if _local(event.tag) != "Event":
            raise ValueError("not an event")
        events.append(_event_fields(event))
    return events


def _event_fields(event: ET.Element) -> dict[str, str] | None:
    system = _child(event, "System")
    data = _child(event, "EventData")
    if system is None or data is None:
        return None
    provider = _child(system, "Provider")
    event_id = _child(system, "EventID")
    created = _child(system, "TimeCreated")
    if provider is None or event_id is None or created is None:
        return None
    fields = {
        "Provider": provider.get("Name", ""),
        "EventID": (event_id.text or "").strip(),
        "SystemTime": created.get("SystemTime", ""),
    }
    items = [item for item in data if _local(item.tag) == "Data"]
    names = [item.get("Name") for item in items]
    if all(name is not None for name in names) and items:
        pairs = zip((str(name) for name in names), items)
    elif all(name is None for name in names) and len(items) >= len(POSITIONAL_FIELDS):
        pairs = zip(POSITIONAL_FIELDS, items)
    else:
        return None
    for name, item in pairs:
        if name in KEPT_FIELDS:
            fields[name] = (item.text or "").strip()
    if not KEPT_FIELDS <= fields.keys():
        return None
    return fields


def _hex(value: str, pattern: re.Pattern[str]) -> int | None:
    match = pattern.fullmatch(value)
    return int(match.group(1), 16) if match else None


def _system_time(value: str) -> float | None:
    match = _SYSTEM_TIME.fullmatch(value)
    if not match:
        return None
    moment = datetime.strptime(match.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    fraction = match.group(2) or "0"
    return moment.timestamp() + int(fraction) / 10 ** len(fraction)


def _creation_wall(value: str) -> float | None:
    ticks = _hex(value, _PREFIXED_HEX)
    if ticks is None or ticks < FILETIME_EPOCH_OFFSET:
        return None
    return (ticks - FILETIME_EPOCH_OFFSET) / 10_000_000


def unknown_record(reason: str) -> dict[str, str]:
    if reason not in REASONS:
        raise ValueError("unknown reason")
    return {"status": "unknown", "code": CODE_TEXT, "reason": reason}



def is_valid_record(record: Any) -> bool:
    """True only for the two record shapes this module emits, field by field."""
    if not isinstance(record, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in record.items()
    ):
        return False
    if record.get("code") != CODE_TEXT:
        return False
    if record.get("status") == "unknown":
        return set(record) == {"status", "code", "reason"} and record["reason"] in REASONS
    if record.get("status") == "matched":
        return (
            set(record) == {"status", "code", "module", "moduleVersion", "offset"}
            and record["module"].lower() != "unknown"
            and _MODULE.fullmatch(record["module"]) is not None
            and _VERSION.fullmatch(record["moduleVersion"]) is not None
            and _RECORD_OFFSET.fullmatch(record["offset"]) is not None
        )
    return False


def _sanitize(fields: dict[str, str]) -> dict[str, str]:
    module = re.split(r"[\\/]", fields["ModuleName"])[-1]
    if module.lower() == "unknown":
        return unknown_record("unknown-module")
    version = fields["ModuleVersion"]
    offset = _hex(fields["FaultingOffset"], _HEX)
    if not _MODULE.fullmatch(module) or not _VERSION.fullmatch(version) or offset is None:
        return unknown_record("unsafe-field")
    return {
        "status": "matched",
        "code": CODE_TEXT,
        "module": module,
        "moduleVersion": version,
        "offset": f"0x{offset:x}",
    }


def _evaluate(
    raw: bytes, *, pid: int, first_wall: float, ended_wall: float, last_wall: float
) -> dict[str, str] | None:
    try:
        events = parse_events(raw)
    except (ET.ParseError, ValueError):
        return unknown_record("unparseable-output")
    matches: list[dict[str, str]] = []
    unreadable = 0
    for fields in events:
        if fields is None:
            unreadable += 1
            continue
        if fields["Provider"] != PROVIDER or fields["EventID"] != EVENT_ID:
            continue
        logged = _system_time(fields["SystemTime"])
        event_pid = _hex(fields["ProcessId"], _PREFIXED_HEX)
        code = _hex(fields["ExceptionCode"], _HEX)
        created = _creation_wall(fields["ProcessCreationTime"])
        if logged is None or event_pid is None or code is None or created is None:
            unreadable += 1
            continue
        if (
            event_pid == pid
            and code == ACCESS_VIOLATION
            and first_wall <= logged <= last_wall
            and first_wall <= created <= ended_wall + WINDOW_SLACK_SECONDS
        ):
            matches.append(fields)
    if len(matches) > 1 or (matches and unreadable):
        return unknown_record("ambiguous-events")
    if matches:
        return _sanitize(matches[0])
    if unreadable:
        return unknown_record("unparseable-event")
    if len(events) >= QUERY_LIMIT:
        return unknown_record("truncated")
    return None


def attribute_access_violation(
    *,
    pid: Any,
    started_wall: Any,
    ended_wall: Any,
    budget_seconds: float,
    query: QueryRunner | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, str]:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return unknown_record("no-pid")
    if not isinstance(started_wall, (int, float)) or not isinstance(ended_wall, (int, float)):
        return unknown_record("no-window")
    if not budget_seconds > 0:
        return unknown_record("no-time-budget")
    runner = query if query is not None else run_wevtutil
    first_wall = float(started_wall) - WINDOW_SLACK_SECONDS
    last_wall = float(ended_wall) + budget_seconds + WINDOW_SLACK_SECONDS
    xpath = build_query(first_wall, last_wall)
    deadline = monotonic() + budget_seconds
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            return unknown_record("no-matching-event")
        try:
            raw = runner(xpath, remaining)
        except QueryTimeout:
            return unknown_record("query-timeout")
        except QueryFailed:
            return unknown_record("query-failed")
        verdict = _evaluate(
            raw, pid=pid, first_wall=first_wall, ended_wall=float(ended_wall), last_wall=last_wall
        )
        if verdict is not None:
            return verdict
        sleep(min(POLL_INTERVAL_SECONDS, max(0.0, deadline - monotonic())))
