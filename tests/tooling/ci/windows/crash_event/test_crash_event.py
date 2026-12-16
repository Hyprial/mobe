"""Synthetic tests for the access-violation attribution helper.

Decision (2026-12-16, tier 2 full suite).  Wave 5 run 1 of two shards ended
with 0xC0000005 from the pytest controller while faulthandler named no current
thread, so the Python stacks could not say where the fault was.  The helper
reads Application Error event 1000 for that exact child and keeps only the
faulting module basename, its version and the module-relative offset.  These
tests feed it synthetic wevtutil output: one exact match, every way an event can
fail to be this child, two candidate events, private fields, and every query
failure.  Anything but one clean match is UNKNOWN with a fixed reason.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any

import pytest

from scripts.ci.windows import crash_event as crash_event_module
from scripts.ci.windows.crash_event import (
    QUERY_LIMIT,
    REASONS,
    QueryFailed,
    QueryTimeout,
    attribute_access_violation,
    is_access_violation,
    is_valid_record,
    run_wevtutil,
    unknown_record,
)
from tests.tooling.ci.windows.crash_event.events import (
    ENDED,
    PID,
    SECRET_MARKERS,
    STARTED,
    event_xml,
    output,
)

MATCHED = {
    "status": "matched",
    "code": "0xc0000005",
    "module": "ucrtbase.dll",
    "moduleVersion": "10.0.20348.2849",
    "offset": "0x1e3be",
}


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += max(seconds, 0.01)


class FakeQuery:
    def __init__(self, clock: FakeClock, *results: Any) -> None:
        self.clock = clock
        self.results = list(results)
        self.calls: list[tuple[str, float]] = []

    def __call__(self, query: str, timeout: float) -> bytes:
        self.calls.append((query, timeout))
        result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        self.clock.now += 0.25
        if isinstance(result, BaseException):
            raise result
        return result


def attribute(*results: Any, budget: float = 10.0, pid: Any = PID) -> tuple[dict[str, str], FakeQuery]:
    clock = FakeClock()
    query = FakeQuery(clock, *results)
    record = attribute_access_violation(
        pid=pid,
        started_wall=STARTED,
        ended_wall=ENDED,
        budget_seconds=budget,
        query=query,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )
    return record, query


def unknown(reason: str) -> dict[str, str]:
    return {"status": "unknown", "code": "0xc0000005", "reason": reason}


@pytest.mark.parametrize("named", [False, True])
def test_one_exact_event_yields_only_module_version_and_relative_offset(named: bool) -> None:
    record, query = attribute(output(event_xml(named=named)))

    assert record == MATCHED
    assert len(query.calls) == 1
    xpath, timeout = query.calls[0]
    assert "Provider[@Name='Application Error']" in xpath
    assert "EventID=1000" in xpath
    assert "TimeCreated[@SystemTime>=" in xpath
    assert 0 < timeout <= 10.0


def test_utf16_output_is_read_like_utf8() -> None:
    raw = ("\ufeff" + event_xml()).encode("utf-16-le")

    record, _ = attribute(raw)

    assert record == MATCHED


def test_private_event_fields_never_reach_the_record() -> None:
    raw = output(event_xml(module="C:\\SECRET-MODULE-DIR\\ucrtbase.dll"))

    record, _ = attribute(raw)
    text = json.dumps(record)

    assert record == MATCHED
    assert set(record) == {"status", "code", "module", "moduleVersion", "offset"}
    for marker in SECRET_MARKERS:
        assert marker not in text
    assert f"{PID:x}" not in text and str(PID) not in text


@pytest.mark.parametrize(
    "event",
    [
        event_xml(pid=PID + 1),
        event_xml(code="c0000409"),
        event_xml(created=STARTED - 30.0),
        event_xml(created=ENDED + 5.0),
        event_xml(when=STARTED - 30.0),
        event_xml(provider="Windows Error Reporting"),
        event_xml(event_id=1001),
    ],
    ids=["pid", "code", "created-before", "created-after", "logged-before", "provider", "event-id"],
)
def test_an_event_that_is_not_this_child_is_unknown_after_the_budget(event: str) -> None:
    record, query = attribute(output(event), budget=3.0)

    assert record == unknown("no-matching-event")
    assert len(query.calls) > 1
    assert all(timeout <= 3.0 for _, timeout in query.calls)


def test_no_event_is_unknown_and_stops_at_the_budget() -> None:
    record, query = attribute(b"", budget=2.0)

    assert record == unknown("no-matching-event")
    assert 1 < len(query.calls) <= 3


def test_an_event_written_after_the_first_query_is_found_on_retry() -> None:
    record, query = attribute(b"", output(event_xml(when=ENDED + 1.0)))

    assert record == MATCHED
    assert len(query.calls) == 2


def test_two_events_for_the_same_child_are_ambiguous() -> None:
    raw = output(event_xml(), event_xml(module="ntdll.dll", offset="0x9a3b"))

    record, _ = attribute(raw)

    assert record == unknown("ambiguous-events")


def test_an_unreadable_event_beside_a_match_is_ambiguous() -> None:
    raw = output(event_xml(), event_xml(pid="6956"))

    record, _ = attribute(raw)

    assert record == unknown("ambiguous-events")


@pytest.mark.parametrize(
    "event",
    [
        event_xml(pid="not-a-pid"),
        event_xml(created="yesterday"),
        event_xml(drop=("ProcessCreationTime",), named=True),
    ],
    ids=["pid", "creation-time", "missing-field"],
)
def test_an_unreadable_candidate_is_unknown(event: str) -> None:
    record, query = attribute(output(event))

    assert record == unknown("unparseable-event")
    assert len(query.calls) == 1


def test_an_unknown_module_keeps_no_offset_because_it_is_an_address() -> None:
    raw = output(event_xml(module="unknown", offset="0x00007ffb12345678"))

    record, _ = attribute(raw)

    assert record == unknown("unknown-module")
    assert "12345678" not in json.dumps(record)


@pytest.mark.parametrize(
    "fields",
    [
        {"module": "evil name.dll"},
        {"module": ""},
        {"version": "10.0 (WinBuild)"},
        {"offset": "0xZZ"},
        {"offset": "0x" + "1" * 17},
    ],
    ids=["module-space", "module-empty", "version", "offset-hex", "offset-width"],
)
def test_a_field_outside_its_strict_shape_is_unknown(fields: dict[str, str]) -> None:
    record, _ = attribute(output(event_xml(**fields)))

    assert record == unknown("unsafe-field")


def test_a_full_page_without_a_match_is_truncated() -> None:
    raw = output(*[event_xml(pid=PID + index + 1) for index in range(QUERY_LIMIT)])

    record, query = attribute(raw)

    assert record == unknown("truncated")
    assert len(query.calls) == 1


def test_output_that_is_not_event_xml_is_unknown() -> None:
    record, _ = attribute(b"<Event><System>")

    assert record == unknown("unparseable-output")


@pytest.mark.parametrize(
    ("error", "reason"),
    [(QueryTimeout(), "query-timeout"), (QueryFailed(), "query-failed")],
)
def test_a_failed_query_is_unknown(error: Exception, reason: str) -> None:
    record, query = attribute(error)

    assert record == unknown(reason)
    assert len(query.calls) == 1


@pytest.mark.parametrize(("pid", "budget"), [(None, 10.0), (0, 10.0), (PID, 0.0), (PID, -1.0)])
def test_no_pid_or_no_budget_is_unknown_without_a_query(pid: Any, budget: float) -> None:
    record, query = attribute(output(event_xml()), budget=budget, pid=pid)

    assert record["status"] == "unknown"
    assert record["reason"] == ("no-pid" if budget > 0 else "no-time-budget")
    assert query.calls == []


def test_every_record_the_helper_emits_passes_the_shape_check() -> None:
    assert is_valid_record(MATCHED)
    for reason in REASONS:
        assert is_valid_record(unknown_record(reason))
    with pytest.raises(ValueError):
        unknown_record("C:\\SECRET-APP-PATH")


@pytest.mark.parametrize(
    "record",
    [
        None,
        ["matched"],
        {},
        {**MATCHED, "path": "x"},
        {**MATCHED, "code": "0xc0000409"},
        {**MATCHED, "module": "C:\\SECRET-MODULE-DIR\\ucrtbase.dll"},
        {**MATCHED, "module": "unknown"},
        {**MATCHED, "moduleVersion": "10.0 (SECRET-HOST)"},
        {**MATCHED, "offset": "0x00007FFB12345678"},
        {**MATCHED, "offset": 123},
        {"status": "unknown", "code": "0xc0000005", "reason": "C:\\SECRET-APP-PATH"},
        {"status": "unknown", "code": "0xc0000005", "reason": "no-pid", "detail": "x"},
        {"status": "matched", "code": "0xc0000005", "reason": "no-pid"},
        {"status": "other", "code": "0xc0000005"},
    ],
)
def test_the_shape_check_rejects_anything_else(record: Any) -> None:
    assert not is_valid_record(record)


def test_only_the_access_violation_code_selects_attribution() -> None:
    assert is_access_violation(3221225477)
    assert is_access_violation(-1073741819)
    for code in (None, 0, 1, 3221226505, -1073740791, 3221225725, 3221225786, -11):
        assert not is_access_violation(code)


def test_wevtutil_is_a_bounded_read_only_query(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[list[str], dict[str, Any]]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        seen.append((list(argv), kwargs))
        return subprocess.CompletedProcess(argv, 0, b"<Event/>", b"")

    monkeypatch.setattr(crash_event_module.subprocess, "run", fake_run)

    assert run_wevtutil("*[System[(EventID=1000)]]", 4.5) == b"<Event/>"
    argv, kwargs = seen[0]
    assert argv[:3] == ["wevtutil", "qe", "Application"]
    assert argv[3] == "/q:*[System[(EventID=1000)]]"
    assert set(argv[4:]) == {"/f:xml", "/rd:true", f"/c:{QUERY_LIMIT}"}
    assert kwargs["timeout"] == 4.5
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["capture_output"] is True
    assert not kwargs.get("shell")


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (subprocess.TimeoutExpired(["wevtutil"], 1.0), QueryTimeout),
        (OSError(2, "C:\\SECRET-APP-PATH"), QueryFailed),
        (subprocess.CompletedProcess(["wevtutil"], 5, b"", b"C:\\SECRET-APP-PATH"), QueryFailed),
    ],
    ids=["timeout", "missing-tool", "nonzero"],
)
def test_wevtutil_failures_raise_without_their_text(
    monkeypatch: pytest.MonkeyPatch, outcome: Any, expected: type[Exception]
) -> None:
    def fake_run(argv: list[str], **kwargs: Any) -> Any:
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(crash_event_module.subprocess, "run", fake_run)

    with pytest.raises(expected) as raised:
        run_wevtutil("*", 1.0)
    assert "SECRET" not in str(raised.value)
    assert raised.value.__cause__ is None
