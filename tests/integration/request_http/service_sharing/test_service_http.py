"""Service sharing through an isolated daemon and authenticated request HTTP."""


def test_service_admission_and_redaction(http_server):
    def call(method, params, **kwargs):
        status, _, payload = http_server.request(
            "POST", f"/daemon/request/service.{method}", body=params, **kwargs
        )
        return status, payload

    grant = {"org": "group-demo", "port": 8447, "device": "@members"}
    for method in ("grant", "grants", "revoke", "connect", "disconnect", "guide", "list"):
        status, error = call(method, {}, token="wrong")
        assert (status, error["dispatch"]) == (401, "not-dispatched")

    for field, value in (
        ("credential", {"raw": "private-value"}),
        ("credential", "private-value"),
        ("note", ["private-value"]),
        ("confirmedBy", "private-value"),
        ("owner", "private-value"),
    ):
        status, error = call("grant", {**grant, field: value})
        assert status == 400 and error["dispatch"] == "not-dispatched", error
        assert "private-value" not in str(error)

    status, response = call("list", {})
    assert status == 200, response
    result = response["result"]
    assert result["services"] == []
    assert set(result["registry"]) == {"source", "failed"}
    assert isinstance(result["registry"]["failed"], bool)
    status, response = call("disconnect", {"name": "missing"})
    assert status == 200, response
    assert response["result"] == {"name": "missing", "removed": False}

    status, _, document = http_server.request("GET", "/openapi.json")
    assert status == 200
    schemas = document["components"]["schemas"]
    params = schemas["params.service.grant"]["properties"]
    assert {"credential", "note"} <= params.keys()
    assert "confirmedBy" not in params
    connect = schemas["result.service.connect"]["properties"]
    assert set(connect) == {"service", "safeGuide"}
    mapping = {"name", "state", "localPort", "errorCode"}
    assert set(connect["service"]["properties"]) == mapping
    listing = schemas["result.service.list"]["properties"]
    assert set(listing["services"]["items"]["properties"]) == mapping
    guide = schemas["result.service.guide"]["properties"]
    assert set(guide) == {"entry", "source", "safeGuide"}
    assert set(guide["entry"]["properties"]) == {"name", "localPort"}
    grants = schemas["result.service.grants"]["properties"]
    assert {"documentCount", "documentLimit", "unreadableOrgs", "limitedGrantors"} <= grants.keys()
    for direction in ("granted", "received"):
        endpoint = grants[direction]["items"]["properties"]["service"]
        assert "note" not in str(endpoint)


def test_service_result_projection_preserves_status_without_private_text():
    from jsonschema import Draft202012Validator

    from mobe.core.edge.api.request_catalog.service import SERVICE_BINDINGS
    from mobe.core.edge.api.request_catalog.service.examples import SERVICE_EXAMPLES
    from mobe.kernel import example_to_json, project_http_result

    private = "private registry text"
    projections = {spec.name: project_http_result(spec.result_schema) for spec, _ in SERVICE_BINDINGS}
    success = {
        examples.method: example_to_json(next(case for case in examples.cases if case.kind == "success"))["result"]
        for examples in SERVICE_EXAMPLES
    }

    def public(method):
        projection = projections[method]
        source = success[method]
        result = projection.filter(source)
        Draft202012Validator(projection.schema).validate(result)
        assert private in str(source)
        assert private not in str(result)
        return result

    raw = {"env": {"VALUE": private}, "auth": private, "guide": private}
    success["service.connect"].update(raw)
    success["service.guide"]["entry"].update(raw, usage=private)
    assert public("service.connect")["service"]["state"] == "listening"
    assert public("service.guide")["source"] == "discovery"

    listing = success["service.list"]
    listing["registry"].update(error=private, failed=True)
    listing["services"][0].update(pathDetail=private, lastError=private)
    assert public("service.list")["registry"]["failed"] is True

    success["service.grant"]["grant"]["service"]["note"] = private
    assert public("service.grant")["grant"]["effective"] is True
    grants = success["service.grants"]
    grants["granted"][0]["service"]["note"] = private
    grants["received"][0]["service"]["note"] = private
    grants["limitedGrantors"] = [{"org": "group-demo", "grantor": None, "reason": "deadline"}]
    grants["unreadableOrgs"] = ["group-other"]
    result = public("service.grants")
    assert result["received"][0]["entryId"] is None
    assert result["received"][0]["keyStored"] is False
    assert result["limitedGrantors"] == grants["limitedGrantors"]
    assert result["unreadableOrgs"] == grants["unreadableOrgs"]
