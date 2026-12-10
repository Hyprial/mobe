"""The agent cell's ``responsibility`` param (GUI rework C3, owner #11).

Decision: the key is free-form cell data read and written as-is through
``agent.cell.get``/``agent.cell.update``.  The update declaration bounds it
to a string of 1-500 characters, so a longer, empty or non-string value is
refused with ``INVALID_ARGUMENT`` before the cell runtime is touched.  The
read leaves it open, so a stored value outside the bound is still read.

Decision (2026-12-09): the published ``responsibility-too-long`` example must
be what the registry really answers, so a test replays its params and compares
code, message and data with the refusal.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from mobe.core.edge.api.request_catalog.agent.cell import (
    AGENT_CELL_GET,
    AGENT_CELL_GET_SPEC,
    AGENT_CELL_UPDATE,
    AGENT_CELL_UPDATE_SPEC,
    CELL_BINDINGS,
    CELL_EXAMPLES,
)
from mobe.core.edge.api.request_catalog.registry import MethodRegistry
from mobe.kernel import DaemonRequestError, example_to_json, ipc_errors
from tests.daemon.application.cell_admin.test_service import (
    AGENT_URI,
    _make_app,
    _make_cell,
    _make_snapshot,
)

MAX = 500


def _registry_and_app() -> tuple[MethodRegistry, Any]:
    registry = MethodRegistry.from_bindings(CELL_BINDINGS)
    registry.verify()
    app, _ = _make_app(cell=_make_cell(revision=7), snapshot=_make_snapshot(revision=7, effective_revision=7))
    return registry, app


def _update(registry: MethodRegistry, app: Any, responsibility: Any) -> Any:
    params = {
        "cell.entry": AGENT_URI,
        "cell.members": {AGENT_URI: {"kind": "claude"}},
        "responsibility": responsibility,
    }
    return registry.invoke(app, AGENT_CELL_UPDATE, {"name": "worker", "expectedRevision": 7, "params": params})


def test_a_responsibility_of_500_characters_is_stored_and_read_back() -> None:
    registry, app = _registry_and_app()
    text = "r" * MAX
    _update(registry, app, text)
    assert app._cell_runtime.update_calls[0]["params"]["responsibility"] == text
    fetched = registry.invoke(app, AGENT_CELL_GET, {"name": "worker"})
    assert fetched["cell"]["params"]["responsibility"] == text


@pytest.mark.parametrize(
    "value",
    ["r" * (MAX + 1), "", 5, None, ["release"]],
    ids=["too-long", "empty", "number", "null", "list"],
)
def test_a_responsibility_outside_the_declaration_is_refused(value: Any) -> None:
    registry, app = _registry_and_app()
    with pytest.raises(DaemonRequestError) as refused:
        _update(registry, app, value)
    assert refused.value.code == ipc_errors.INVALID_ARGUMENT
    assert app._cell_runtime.update_calls == []


def test_update_declares_the_key_and_the_read_leaves_it_open() -> None:
    update_params = AGENT_CELL_UPDATE_SPEC.params_schema["properties"]["params"]
    declared = dict(update_params["properties"]["responsibility"])
    declared.pop("description", None)
    assert declared == {"type": "string", "minLength": 1, "maxLength": MAX}
    get_params = AGENT_CELL_GET_SPEC.result_schema["properties"]["cell"]["properties"]["params"]
    assert "responsibility" not in get_params.get("properties", {})


@pytest.mark.parametrize(
    "stored",
    ["r" * (MAX + 1), "", 5, None, ["release"]],
    ids=["too-long", "empty", "number", "null", "list"],
)
def test_a_stored_value_outside_the_bound_is_still_read(stored: Any) -> None:
    registry = MethodRegistry.from_bindings(CELL_BINDINGS)
    registry.verify()
    base = _make_cell(revision=7)
    cell = dataclasses.replace(base, params={**base.params, "responsibility": stored})
    app, _ = _make_app(cell=cell, snapshot=_make_snapshot(revision=7, effective_revision=7))
    fetched = registry.invoke(app, AGENT_CELL_GET, {"name": "worker"})
    assert fetched["cell"]["params"]["responsibility"] == stored


def test_the_too_long_example_is_the_real_refusal() -> None:
    registry, app = _registry_and_app()
    (case,) = [
        example_to_json(case)
        for examples in CELL_EXAMPLES
        if examples.method == AGENT_CELL_UPDATE
        for case in examples.cases
        if case.name == "responsibility-too-long"
    ]
    assert len(case["params"]["params"]["responsibility"]) > MAX
    with pytest.raises(DaemonRequestError) as refused:
        registry.invoke(app, AGENT_CELL_UPDATE, case["params"])
    actual = {"code": refused.value.code, "message": str(refused.value)}
    if refused.value.data is not None:
        actual["data"] = refused.value.data
    assert actual == case["error"]
    assert app._cell_runtime.update_calls == []
