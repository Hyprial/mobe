from __future__ import annotations

from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.transport.transport.zenoh.link_diagnostics import (
    ZenohLinkDiagnosticsMixin,
)


class FakeDiagnostics(ZenohLinkDiagnosticsMixin):
    def __init__(self) -> None:
        self._diagnostic_guard = __import__("threading").Lock()
        self._link_opened_at = {}
        self._endpoint_peers = {}
        self._peer_endpoint_history = {}
        self._map_peer_remap_count = 0
        self._zenoh_link_delete_count = 0
        self._diagnostic_session_contexts = {}
        self.events = []

    def _offer_diagnostic(self, item: tuple[str, dict[str, object]]) -> None:
        self.events.append(item)

    def _emit_diagnostic(self, *_args: object, **_kwargs: object) -> None:
        return None


def link(zid: str, src: str, dst: str, kind: str, reason: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        link=SimpleNamespace(zid=zid, src=src, dst=dst),
        kind=kind,
        reason=reason,
    )


def event_fields(diagnostics: FakeDiagnostics, index: int = -1) -> dict[str, object]:
    event, fields = diagnostics.events[index]
    assert event == "link"
    return fields


@pytest.mark.parametrize(
    ("kind", "reason", "expected_reason"),
    [
        ("DELETE", None, "native-cause-unavailable"),
        ("DELETE", "remote reset", "remote reset"),
    ],
)
def test_delete_reason_priority_and_missing_put_age(
    kind: str,
    reason: str | None,
    expected_reason: str,
) -> None:
    diagnostics = FakeDiagnostics()
    diagnostics._queue_link_event(
        link("zid-a", "tcp/127.0.0.1:50000", "tcp/127.0.0.1:7447", kind, reason)
    )

    fields = event_fields(diagnostics)
    assert fields["ageMs"] is None
    assert fields["reason"] == expected_reason
    assert diagnostics._zenoh_link_delete_count == 1


def test_history_put_then_delete_preserves_put_attribution() -> None:
    diagnostics = FakeDiagnostics()
    diagnostics.set_endpoint_peers({"peer-a": "tcp/127.0.0.1:7447"})
    identity = link("zid-a", "tcp/127.0.0.1:50000", "tcp/127.0.0.1:7447", "PUT")
    diagnostics._queue_link_event(identity)
    diagnostics._queue_link_event(
        link("zid-a", "tcp/127.0.0.1:50000", "tcp/127.0.0.1:7447", "DELETE")
    )

    fields = event_fields(diagnostics)
    assert fields["peerNode"] == "peer-a"
    assert fields["localEphemeralPort"] == 50000
    assert fields["peerMapPort"] == 7447
    assert fields["ageMs"] is not None


def test_duplicate_delete_is_counted_twice() -> None:
    diagnostics = FakeDiagnostics()
    identity = ("zid-a", "tcp/127.0.0.1:50001", "tcp/127.0.0.1:7448")
    diagnostics._queue_link_event(link(*identity, "PUT"))
    diagnostics._queue_link_event(link(*identity, "DELETE"))
    diagnostics._queue_link_event(link(*identity, "DELETE"))

    assert diagnostics._zenoh_link_delete_count == 2
    assert event_fields(diagnostics, -1)["ageMs"] is None


def test_old_and_new_session_events_are_keyed_by_link_identity() -> None:
    diagnostics = FakeDiagnostics()
    old = link("zid-old", "tcp/127.0.0.1:50002", "tcp/127.0.0.1:7449", "PUT")
    new = link("zid-new", "tcp/127.0.0.1:50002", "tcp/127.0.0.1:7450", "PUT")
    diagnostics._queue_link_event(old)
    diagnostics._queue_link_event(new)
    diagnostics._queue_link_event(
        link("zid-old", "tcp/127.0.0.1:50002", "tcp/127.0.0.1:7449", "DELETE")
    )
    diagnostics._queue_link_event(
        link("zid-new", "tcp/127.0.0.1:50002", "tcp/127.0.0.1:7450", "DELETE")
    )

    assert event_fields(diagnostics, -2)["ageMs"] is not None
    assert event_fields(diagnostics, -1)["ageMs"] is not None


def test_remap_after_put_does_not_change_saved_delete_attribution() -> None:
    diagnostics = FakeDiagnostics()
    diagnostics.set_endpoint_peers({"peer-a": "tcp/127.0.0.1:7451"})
    identity = link("zid-a", "tcp/127.0.0.1:50003", "tcp/127.0.0.1:7451", "PUT")
    diagnostics._queue_link_event(identity)
    diagnostics.set_endpoint_peers({"peer-a": "tcp/127.0.0.1:7452"})
    diagnostics._queue_link_event(
        link("zid-a", "tcp/127.0.0.1:50003", "tcp/127.0.0.1:7451", "DELETE")
    )

    fields = event_fields(diagnostics)
    assert fields["peerMapPort"] == 7451
    assert diagnostics._map_peer_remap_count == 1


def test_late_old_session_delete_uses_saved_close_reason() -> None:
    diagnostics = FakeDiagnostics()
    identity = link("zid-old", "tcp/127.0.0.1:50004", "tcp/127.0.0.1:7453", "PUT")
    diagnostics._queue_link_event(identity)
    context = {"closeReason": "recovery-race-close"}
    diagnostics._queue_link_event(
        link("zid-old", "tcp/127.0.0.1:50004", "tcp/127.0.0.1:7453", "DELETE"),
        context,
    )

    assert event_fields(diagnostics)["reason"] == "session_close:recovery-race-close"
