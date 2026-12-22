"""A grant admits only to an exposure of its own kind; an unexpose reports what it left.

Decision (D4 slice 2, t1rd 2026-12-07): the model gateway is authorized by the
mobe service grant, so a grant on a model-gateway exposure is issued like any
other and records the kind in service.kind. A grant counts for a port only
while the port is exposed under the same kind: a general grant left behind
by an unexpose that could not revoke it does not open a model gateway exposed
later on that port, and the other way round. An unexpose whose revocation
failed still removes the port and lists, in unrevoked, each org and grant it
could not revoke, instead of swallowing them into a log line.

The daemon here is real and only the sidecar is the fixture, as in the wiring
tests; the revocation failure is the one stand-in, because a failing OrgFS
write is what leaves a grant behind in practice.
"""

from __future__ import annotations

from typing import Any

import pytest

from mobe.core.domain.cells.service_grants.service import ServiceGrantService
from mobe.core.edge.api.request_catalog import network as network_catalog
from mobe.kernel import UNREVOKED_CODES, DaemonRequestError, ipc_errors
from tests.daemon.service_grants.enforcement._support import BOB_NODE, CAROL_NODE, ORG, PORT
from tests.daemon.service_grants.enforcement.wiring.test_enforcement_wiring import (
    BOB_KEY,
    CAROL_KEY,
    _expose,
    _grant,
    _last_keys,
    harness,
    make_daemon,
)

_FIXTURES = (harness, make_daemon)
GATEWAY = "model-gateway"


def _exposure(daemon: Any) -> dict[str, Any]:
    [record] = [item for item in daemon.harness.exposures.list() if item["port"] == PORT]
    return {key: record[key] for key in ("port", "target", "proxyProtocol")}


def _refuse_revocation(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(self: ServiceGrantService, org: str, grant_id: str, *, grantor: tuple[str, str]) -> dict[str, Any]:
        raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "directory unavailable")

    monkeypatch.setattr(ServiceGrantService, "_revoke", refused)


def _effective(daemon: Any) -> list[tuple[str, str | None]]:
    granted = daemon.app.handle("service.grants", {"org": ORG})["granted"]
    return [(item["grantId"], item["service"].get("kind")) for item in granted if item["effective"]]


def test_a_general_grant_left_by_an_unexpose_does_not_open_a_model_gateway(
    make_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon = make_daemon()
    exposure = _exposure(daemon)
    left = _grant(daemon, BOB_NODE)["grantId"]
    assert _last_keys(daemon) == [BOB_KEY]

    _refuse_revocation(monkeypatch)
    result = daemon.app.handle("network.unexpose", {"port": PORT})
    monkeypatch.undo()
    assert result == {
        "port": PORT,
        "removed": True,
        "unrevoked": [{"org": ORG, "grantId": left, "code": ipc_errors.SERVICE_UNAVAILABLE}],
    }

    _expose(daemon, {**exposure, "kind": GATEWAY})

    assert _last_keys(daemon) == []
    assert _effective(daemon) == [(left, None)]

    gateway = _grant(daemon, CAROL_NODE)
    assert gateway["service"]["kind"] == GATEWAY
    assert _last_keys(daemon) == [CAROL_KEY]


def test_a_model_gateway_grant_left_by_an_unexpose_does_not_open_a_general_service(
    make_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon = make_daemon()
    exposure = _exposure(daemon)
    daemon.app.handle("network.unexpose", {"port": PORT})
    _expose(daemon, {**exposure, "kind": GATEWAY})
    left = _grant(daemon, CAROL_NODE)["grantId"]
    assert _last_keys(daemon) == [CAROL_KEY]

    _refuse_revocation(monkeypatch)
    daemon.app.handle("network.unexpose", {"port": PORT})
    monkeypatch.undo()
    _expose(daemon, exposure)

    assert _last_keys(daemon) == []
    assert _effective(daemon) == [(left, GATEWAY)]

    _grant(daemon, BOB_NODE)
    assert _last_keys(daemon) == [BOB_KEY]


def test_a_grant_on_the_other_kind_is_a_new_grant_not_a_rewrite(
    make_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same recipient on the same port under another kind gets its own document."""

    daemon = make_daemon()
    exposure = _exposure(daemon)
    general = _grant(daemon, BOB_NODE)["grantId"]
    _refuse_revocation(monkeypatch)
    daemon.app.handle("network.unexpose", {"port": PORT})
    monkeypatch.undo()
    _expose(daemon, {**exposure, "kind": GATEWAY})

    gateway = daemon.app.handle(
        "service.grant", {"org": ORG, "port": PORT, "device": BOB_NODE.slug}
    )

    assert gateway["updated"] is False
    assert gateway["grant"]["grantId"] != general
    assert sorted(_effective(daemon), key=str) == sorted(
        [(general, None), (gateway["grant"]["grantId"], GATEWAY)], key=str
    )


def test_an_unexpose_that_revoked_everything_reports_nothing_unrevoked(make_daemon: Any) -> None:
    daemon = make_daemon()
    _grant(daemon, BOB_NODE)

    assert daemon.app.handle("network.unexpose", {"port": PORT}) == {
        "port": PORT,
        "removed": True,
        "unrevoked": [],
    }
    assert _effective(daemon) == []


def test_an_unexpose_whose_whole_revocation_failed_says_so(
    make_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon = make_daemon()
    _grant(daemon, BOB_NODE)

    def refused(self: ServiceGrantService, port: int) -> dict[str, Any]:
        raise OSError("/private/state/orgfs")

    monkeypatch.setattr(ServiceGrantService, "revoke_all_for_port", refused)

    result = daemon.app.handle("network.unexpose", {"port": PORT})

    assert result == {
        "port": PORT,
        "removed": True,
        "unrevoked": [{"org": "*", "grantId": None, "code": ipc_errors.SERVICE_UNAVAILABLE}],
    }
    assert "OSError" not in str(result) and "/private" not in str(result)


def test_a_whole_step_failure_with_a_grant_code_keeps_that_code(
    make_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon = make_daemon()
    _grant(daemon, BOB_NODE)

    def refused(self: ServiceGrantService, port: int) -> dict[str, Any]:
        raise DaemonRequestError(ipc_errors.SERVICE_NOT_AUTHORIZED, "not authorized to list orgs")

    monkeypatch.setattr(ServiceGrantService, "revoke_all_for_port", refused)

    result = daemon.app.handle("network.unexpose", {"port": PORT})

    assert result["unrevoked"] == [{"org": "*", "grantId": None, "code": ipc_errors.SERVICE_NOT_AUTHORIZED}]


def test_a_whole_step_failure_with_another_daemon_code_is_unavailable(
    make_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon = make_daemon()
    _grant(daemon, BOB_NODE)

    def rejected(self: ServiceGrantService, port: int) -> dict[str, Any]:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "port must be an integer in 1..65535")

    monkeypatch.setattr(ServiceGrantService, "revoke_all_for_port", rejected)

    result = daemon.app.handle("network.unexpose", {"port": PORT})

    assert result["unrevoked"] == [{"org": "*", "grantId": None, "code": ipc_errors.SERVICE_UNAVAILABLE}]


def test_the_unrevoked_code_is_a_closed_set_of_daemon_error_codes() -> None:
    assert UNREVOKED_CODES == {
        ipc_errors.SERVICE_NOT_AUTHORIZED,
        ipc_errors.SERVICE_NOT_REGISTERED,
        ipc_errors.SERVICE_UNAVAILABLE,
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
    }
    assert network_catalog._UNREVOKED["properties"]["code"] == {"enum": sorted(UNREVOKED_CODES)}
