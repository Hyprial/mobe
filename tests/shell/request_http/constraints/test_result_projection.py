"""Transport-only response fields must never escape through HTTP examples or dispatch."""

from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator

from mobe.gui.request.request_http import server as server_module
from mobe.kernel import (
    MethodExample, MethodExampleError, MethodExampleSet, MethodSpecError, export_openapi,
)
from tests.daemon.ipc.contracts.http_params.test_constraints import declaration
from tests.shell.request_http.constraints.test_params import entries, view
from tests.shell.request_http.test_server import _config, _fake, _http


def closed(**properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


HIDDEN = {"type": "string", "x-mobe-http-forbidden": True}
ROW = closed(name={"type": "string"}, internal=HIDDEN)
RESULT = closed(rows={"type": "array", "items": {"anyOf": [{"type": "null"}, ROW]}},
                private=HIDDEN)
RAW = {"rows": [None, {"name": "demo", "internal": "ipc-only"}], "private": "ipc-only"}
PUBLIC = {"rows": [None, {"name": "demo"}]}
PATH = "/daemon/request/probe.submit"


def test_openapi_examples_and_served_catalog_use_the_same_public_result():
    spec = declaration(result_schema=RESULT)
    cases = MethodExampleSet(
        method=spec.name,
        cases=(
            MethodExample(name="result", kind="success", description="Normal reply.",
                          params={"key": "valid"}, result=RAW),
            MethodExample(name="invalid", kind="invalid-params", description="Bad request.",
                          params=[], error=MethodExampleError("INVALID_ARGUMENT", "invalid params")),
        ),
        empty_not_applicable="The response is a receipt.",
        domain_errors_not_applicable="The probe only echoes.",
    )
    contract = export_openapi([spec], example_sets=[cases])
    operation = contract["paths"][PATH]["post"]
    schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert contract["x-mobe-methods"][0]["resultSchema"] == RESULT
    assert operation["x-mobe-examples"][0]["result"] == PUBLIC
    assert schema.pop("examples") == [PUBLIC]
    assert "ipc-only" not in json.dumps(operation)
    assert schema == view(entries(spec)).routes[spec.name].public_json()["resultSchema"]
    assert Draft202012Validator(schema).is_valid(PUBLIC)
    assert not Draft202012Validator(schema).is_valid(RAW)


def test_http_app_validates_ipc_before_filtering_and_keeps_the_source(tmp_path, monkeypatch):
    rows = entries(declaration(result_schema=RESULT))
    snapshot, _ = _fake(rows)
    replies = [deepcopy(RAW), PUBLIC, {**RAW, "extra": "ipc-only"}]
    first = replies[0]

    def request(method, params, **kwargs):
        if method in {"ping", "daemon.catalog"}:
            return snapshot(method, params, **kwargs)
        return replies.pop(0)

    monkeypatch.setattr(server_module, "daemon_request_declarations", lambda: rows)
    server = server_module.RequestHttpServer(_config(tmp_path), request_once=request)
    server.start()
    try:
        assert _http(server, "POST", PATH, body={"key": "valid"})[0] == 401
        assert len(replies) == 3
        status, _, body = _http(server, "POST", PATH, body={"key": "valid"}, token=server.token)
        assert status == 200
        assert json.loads(body)["result"] == PUBLIC
        assert first == RAW
        for _ in range(2):
            status, _, body = _http(server, "POST", PATH, body={"key": "valid"}, token=server.token)
            assert status == 502
            assert json.loads(body)["dispatch"] == "unknown"
            assert b"ipc-only" not in body
    finally:
        server.shutdown()


@pytest.mark.parametrize("bad", [
    {**ROW, "additionalProperties": {"type": "string"}},
    {"allOf": [ROW]},
    {"anyOf": [ROW, closed(internal={"type": "string"})]},
])
def test_ambiguous_or_open_filtered_results_are_rejected(bad):
    with pytest.raises(MethodSpecError, match="HTTP result"):
        export_openapi([declaration(result_schema=closed(entry=bad))])
