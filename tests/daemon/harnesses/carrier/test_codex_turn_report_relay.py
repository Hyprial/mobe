"""KP-301 (1): the Codex turn-report relay neither retries a refused report forever nor lets it block the queue.

Decision record (2026-12-09, regression layer): a report the member relay
refuses with one of the codes ``agent.member.turn.started|ended`` declare is
dropped with an error line naming the code, and the next report is sent.  Any
other failure is retried with the same ``reportId`` up to eight attempts, then
dropped the same way.  The attempt limit is pinned here as a literal, so a
change to the product constant shows up as a failure.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from mobe.core.edge.api.request_catalog.agent.member import REPORT_REGISTRY
from mobe.core.runtime.harness.carrier.codex_carrier_store import CodexCarrierStore
from mobe.core.runtime.harness.carrier.codex_carrier_support import TurnReportRelay
from mobe.kernel import DaemonRequestError, ipc_errors

ACTOR = "agent:op:node-1:codex-tui"
SESSION_REF = "thread-11111111-2222-3333-4444-555555555555"
ATTEMPT_LIMIT = 8


class Port:
    def __init__(self, refuse: dict[str, Exception]) -> None:
        self.refuse = refuse
        self.sent: list[tuple[str, str]] = []

    def _send(self, phase: str, report_id: str) -> None:
        self.sent.append((phase, report_id))
        error = self.refuse.get(report_id)
        if error is not None:
            raise error

    def turn_started(self, report_id: str, *, delivery_id: str = "") -> None:
        self._send("started", report_id)

    def turn_ended(self, report_id: str, *, status: str, delivery_id: str = "") -> None:
        self._send("ended", report_id)


@pytest.fixture()
def store(tmp_path: Path) -> Iterator[CodexCarrierStore]:
    opened = CodexCarrierStore(tmp_path / "carrier.sqlite3")
    try:
        yield opened
    finally:
        opened.close()


def _relay(
    store: CodexCarrierStore, port: Port, log: list[tuple[str, str, dict[str, object]]]
) -> TurnReportRelay:
    return TurnReportRelay(
        store,
        actor=ACTOR,
        session_ref=SESSION_REF,
        port=port,
        retry_seconds=0.0,
        log=lambda level, event, **fields: log.append((level, event, fields)),
    )


def _pending(store: CodexCarrierStore) -> list[str]:
    return [r.report_id for r in store.pending_turn_reports(ACTOR, SESSION_REF)]


def _drops(log: list[tuple[str, str, dict[str, object]]]) -> list[dict[str, object]]:
    return [
        fields
        for level, event, fields in log
        if level == "error" and event == "worker.carrier.error" and fields.get("stage") == "turn-report"
    ]


def test_the_refused_codes_are_the_ones_the_turn_reports_declare() -> None:
    from mobe.core.runtime.harness.carrier.codex_carrier_support import REFUSED_REPORT_CODES

    declared = {
        error.code
        for name in ("agent.member.turn.started", "agent.member.turn.ended")
        for error in REPORT_REGISTRY.get(name).spec.errors
    }
    assert set(REFUSED_REPORT_CODES) == declared


@pytest.mark.parametrize(
    "code",
    [
        ipc_errors.SESSION_SUPERSEDED,
        ipc_errors.STALE_SESSION,
        ipc_errors.INVALID_ARGUMENT,
        ipc_errors.CALLER_NOT_AUTHORIZED,
        ipc_errors.INBOX_CONTENT_INVALID,
    ],
)
def test_a_report_refused_with_a_declared_code_is_dropped_and_the_next_is_sent(
    store: CodexCarrierStore, code: str
) -> None:
    port = Port({"turn-1": DaemonRequestError(code, "refused")})
    log: list[tuple[str, str, dict[str, object]]] = []
    relay = _relay(store, port, log)
    relay.record("turn-1", "started", None, "")
    relay.record("turn-2", "started", None, "")

    relay.flush()

    assert port.sent == [("started", "turn-1"), ("started", "turn-2")]
    assert _pending(store) == []
    drops = _drops(log)
    assert len(drops) == 1
    assert drops[0]["reportId"] == "turn-1"
    assert drops[0]["daemonCode"] == code


def test_an_unconfirmed_report_is_retried_with_its_id_then_dropped_at_the_limit(
    store: CodexCarrierStore,
) -> None:
    port = Port({"turn-1": ConnectionError("Member turn report was not confirmed")})
    log: list[tuple[str, str, dict[str, object]]] = []
    relay = _relay(store, port, log)
    relay.record("turn-1", "ended", "completed", "")
    relay.record("turn-2", "ended", "completed", "")

    for _ in range(ATTEMPT_LIMIT - 1):
        relay.flush()
    assert port.sent == [("ended", "turn-1")] * (ATTEMPT_LIMIT - 1)
    assert _pending(store) == ["turn-1", "turn-2"]
    assert _drops(log) == []

    relay.flush()

    assert port.sent == [("ended", "turn-1")] * ATTEMPT_LIMIT + [("ended", "turn-2")]
    assert _pending(store) == []
    drops = _drops(log)
    assert len(drops) == 1
    assert drops[0]["reportId"] == "turn-1"
    assert drops[0]["attempts"] == ATTEMPT_LIMIT
    assert "daemonCode" not in drops[0]


def test_a_confirmed_report_resets_the_attempt_count(store: CodexCarrierStore) -> None:
    refusal = ConnectionError("Member turn report was not confirmed")
    port = Port({"turn-1": refusal})
    log: list[tuple[str, str, dict[str, object]]] = []
    relay = _relay(store, port, log)
    relay.record("turn-1", "started", None, "")
    for _ in range(ATTEMPT_LIMIT - 1):
        relay.flush()
    port.refuse = {"turn-2": refusal}
    relay.record("turn-2", "started", None, "")

    relay.flush()
    assert _pending(store) == ["turn-2"]
    for _ in range(ATTEMPT_LIMIT - 2):
        relay.flush()

    assert _pending(store) == ["turn-2"]
    assert _drops(log) == []
