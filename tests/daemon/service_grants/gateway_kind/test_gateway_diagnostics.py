"""Recipient diagnostics must distinguish failures without logging management payloads."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from mobe.core.app.application.netendpoints.gateway_pass import GatewayPass
from mobe.core.domain.cells.service_grants.consumer.maintenance import GatewayView
from mobe.core.edge.adapters.provider.magpie import grants
from mobe.core.runtime.agent.desired_state import ServiceGrantOrigin
from mobe.core.runtime.ports import ModelProviderError
from tests.core.edge.adapters.provider.magpie.test_grant_provider import MAPPING, ORIGIN, Management


class Run:
    def __init__(self, directory: Path):
        self.ledger = directory / "gateway-ledger.json"
        self.management = Management()
        self.events = []
        self.origins = {ORIGIN}
        adapter = grants.MagpieGrantGateways(
            self.management, self.ledger, policy=grants.MagpieMutationPolicy(self.ledger)
        )
        self.gateway = GatewayPass(self, adapter, self._record)

    def gateway_view(self):
        return GatewayView(frozenset(self.origins), frozenset(), frozenset(), frozenset())

    def _record(self, level, component, event, **fields):
        assert (component, event) == ("service", "service.grant.gateway.state")
        self.events.append((level, fields))

    def twice(self):
        for _ in range(2):
            self.gateway(lambda origin: MAPPING)


def warning(state, step, reason):
    return "warn", {**ORIGIN.to_json(), "state": state, "step": step, "reason": reason}


def normal(state):
    return "info", {**ORIGIN.to_json(), "state": state}


def test_ledger_read_reservation_and_release_failures_are_distinct_and_retry(tmp_path):
    run = Run(tmp_path)
    run.ledger.write_bytes(b"private-broken-ledger")
    run.ledger.chmod(0o600)
    run.twice()
    run.ledger.unlink()
    with patch.object(grants, "write_private_file_atomic", side_effect=PermissionError("private-path")):
        run.twice()
    assert run.management.calls == []
    run.twice()
    run.origins.clear()
    with patch.object(grants, "write_private_file_atomic", side_effect=PermissionError("private-path")):
        run.twice()
    assert run.management.rows == []
    run.twice()
    assert [path for path, _ in run.management.calls].count("provider/delete") == 1
    assert run.events == [
        warning("unavailable", "ledger-read", "ledger_unreadable"),
        warning("unavailable", "ledger-write", "ledger_unwritable"),
        normal("ready"),
        warning("withdrawing", "ledger-write", "ledger_unwritable"),
        normal("removed"),
    ]


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (ModelProviderError("authorization_rejected", detail="private-body"), "authorization_rejected"),
        (ModelProviderError("gateway_offline"), "gateway_offline"),
        (ModelProviderError("gateway_response", detail="private-response"), "gateway_response"),
        (ModelProviderError("gateway_response", detail="timeout"), "gateway_timeout"),
        (ModelProviderError("gateway_response", detail="timeout private-response"), "gateway_response"),
        (ModelProviderError("arbitrary-access-key", gateway_status=499, detail="private-detail"), "unknown"),
        (PermissionError("private-home"), "management_unavailable"),
    ],
)
def test_management_emits_only_closed_reasons_and_keeps_recovery_clean(tmp_path, failure, reason):
    run = Run(tmp_path)
    with patch.object(run.management, "request", side_effect=failure):
        run.twice()
    run.twice()
    assert run.events == [warning("unavailable", "management", reason), normal("ready")]


def test_same_state_changed_reason_and_stage_each_emit_once_and_do_not_resave(tmp_path):
    run = Run(tmp_path)
    request = run.management.request

    def lost_save(path, body=None):
        result = request(path, body)
        if path == "provider/save":
            return {"providers": [], "unsafe": "private-response"}
        return result

    for reason in ("gateway_identity", "management_unavailable", "untrusted-a", "untrusted-b"):
        with patch.object(run.management, "request", side_effect=ModelProviderError(reason)):
            run.twice()
    with patch.object(run.management, "request", side_effect=[{"providers": []}, ModelProviderError("outcome_unknown")]):
        run.gateway(lambda origin: MAPPING)
    with patch.object(run.management, "request", side_effect=lost_save):
        run.twice()
    run.twice()
    assert len(run.management.rows) == 1
    assert [p for p, _ in run.management.calls].count("provider/save") == 1
    assert run.events == [
        warning("unavailable", "management", "gateway_identity"),
        warning("unavailable", "management", "management_unavailable"),
        warning("unavailable", "management", "unknown"),
        warning("unavailable", "save", "outcome_unknown"),
        warning("unavailable", "save-readback", "outcome_unknown"),
        normal("ready"),
    ]


def test_delete_request_and_unconfirmed_deletion_are_distinct(tmp_path):
    run = Run(tmp_path)
    run.twice()
    run.origins.clear()
    refused = ModelProviderError("request_refused", detail="private-reply")
    with patch.object(run.management, "request", side_effect=[run.management.state(), refused]):
        run.gateway(lambda origin: MAPPING)
    run.management.delete_keeps = True
    run.twice()
    run.management.delete_keeps = False
    run.twice()
    assert run.events == [
        normal("ready"),
        warning("withdrawing", "delete", "request_refused"),
        warning("withdrawing", "delete-readback", "outcome_unknown"),
        normal("removed"),
    ]


def test_a_failed_save_does_not_label_the_other_grant_or_log_the_response(tmp_path):
    run = Run(tmp_path)
    other = ServiceGrantOrigin("org-other", "grantor", "second")
    run.origins.add(other)
    request = run.management.request

    def fail_one(path, body=None):
        if path == "provider/save" and body["id"] == grants.provider_id(ORIGIN):
            return {"providers": "private-body"}
        return request(path, body)

    with patch.object(run.management, "request", side_effect=fail_one):
        run.twice()
    assert run.events == [
        warning("unavailable", "save-readback", "outcome_unknown"),
        ("info", {**other.to_json(), "state": "ready"}),
    ]


@pytest.mark.parametrize("bad", [[{"id": []}], [{"id": "same"}, {"id": "same"}], [{}]])
def test_malformed_management_ids_never_trigger_save_or_confirm_deletion(tmp_path, bad):
    run = Run(tmp_path)
    with patch.object(run.management, "request", return_value={"providers": bad}) as broken:
        run.gateway(lambda origin: MAPPING)
    broken.assert_called_once_with("providers")
    run.twice()
    run.origins.clear()
    with patch.object(run.management, "request", side_effect=[run.management.state(), {"providers": bad}]):
        run.gateway(lambda origin: MAPPING)
    run.twice()
    assert run.events == [
        warning("unavailable", "management", "gateway_response"),
        normal("ready"),
        warning("withdrawing", "delete-readback", "outcome_unknown"),
        normal("removed"),
    ]


@pytest.mark.parametrize("revoke", [False, True])
def test_edited_provider_reports_conflict_even_if_releasing_ledger_fails(tmp_path, revoke):
    run = Run(tmp_path)
    run.twice()
    run.management.rows[0]["name"] = "private-edited-provider"
    edited = dict(run.management.rows[0])
    if revoke:
        run.origins.clear()
    with patch.object(grants, "write_private_file_atomic", side_effect=PermissionError("private-path")):
        run.twice()
    run.twice()
    run.origins.clear()
    run.twice()
    assert run.management.rows == [edited]
    assert [path for path, _ in run.management.calls if path != "providers"] == ["provider/save"]
    assert run.events == [normal("ready"), warning("conflict", "management", "conflict")]
