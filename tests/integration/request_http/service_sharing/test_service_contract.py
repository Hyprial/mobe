"""The seven service declarations remain useful to both request transports."""

from jsonschema import Draft202012Validator

from mobe.core.edge.api.request_catalog.service import SERVICE_BINDINGS
from mobe.core.edge.api.request_catalog.service.examples import SERVICE_EXAMPLES
from mobe.kernel import example_to_json, project_http_params_schema, validate_method_example_set


def test_examples_and_http_parameters():
    specs = {spec.name: spec for spec, _ in SERVICE_BINDINGS}
    assert len(specs) == len(SERVICE_EXAMPLES) == 7
    for examples in SERVICE_EXAMPLES:
        spec = specs[examples.method]
        validate_method_example_set(spec, examples)
        assert spec.audience == ("local-operator",)
        assert spec.http_exposed
        if spec.name == "service.grant":
            assert spec.http_binding.identity.mode == "local-owner-user-selector"
            assert spec.http_binding.identity.param == "confirmedBy"
        else:
            assert spec.http_binding.identity.mode == "none"
        assert spec.mutates is (spec.name != "service.grants")
        schema = project_http_params_schema(spec.params_schema, spec.http_binding.params_constraints)
        validator = Draft202012Validator(schema)
        for case in examples.cases:
            params = example_to_json(case)["params"]
            assert validator.is_valid(params) == (case.kind != "invalid-params")
            assert not validator.is_valid({**params, "actor": "untrusted"})
        if spec.name == "service.grant":
            assert "confirmedBy" not in schema["properties"]
            assert {"credential", "note"} <= schema["properties"].keys()
            common = {"org": "group-demo", "device": "bob/device-b", "port": 8447, "name": "models"}
            assert validator.is_valid({**common, "credential": {"entryId": "saved"}, "note": "label"})
            assert validator.is_valid({**common, "credential": None, "note": None})
            assert not validator.is_valid({**common, "confirmedBy": "user:other"})
            assert not validator.is_valid({**common, "credential": {"value": "not-a-reference"}})
            assert validator.is_valid({"org": "group-demo", "device": "@members", "port": 8447})
        elif spec.name in {"service.connect", "service.disconnect", "service.guide"}:
            assert not validator.is_valid({"name": "private/value"})


def test_only_safe_fields_are_marked_for_http():
    results = {spec.name: spec.result_schema["properties"] for spec, _ in SERVICE_BINDINGS}

    def visible(properties):
        return {key for key, field in properties.items() if not field.get("x-mobe-http-forbidden")}

    connect = results["service.connect"]
    assert visible(connect) == {"service", "safeGuide"}
    assert visible(connect["service"]["properties"]) == {"name", "localPort", "state", "errorCode"}
    listing = results["service.list"]
    assert listing["services"]["items"] == connect["service"]
    assert visible(listing["registry"]["properties"]) == {"source", "failed"}
    guide = results["service.guide"]
    assert visible(guide["entry"]["properties"]) == {"name", "localPort"}
    assert visible(guide) == {"entry", "source", "safeGuide"}
    grants = results["service.grants"]
    assert {"limitedGrantors", "unreadableOrgs", "documentLimit", "documentCount"} <= visible(grants)
    for view in (results["service.grant"]["grant"], grants["granted"]["items"], grants["received"]["items"]):
        endpoint = view["properties"]["service"]["anyOf"][1]
        assert endpoint["properties"]["note"]["x-mobe-http-forbidden"] is True


def test_gateway_examples_share_one_endpoint_and_mapping():
    from mobe.core.edge.api.request_catalog.network.examples import NETWORK_EXAMPLES

    cases = {
        examples.method: example_to_json(next(case for case in examples.cases if case.kind == "success"))
        for examples in (*NETWORK_EXAMPLES, *SERVICE_EXAMPLES)
    }
    discovered = cases["network.modelGateway"]["result"]
    exposed = cases["network.expose"]["result"]["exposure"]
    granted = cases["service.grant"]["result"]["grant"]
    listed = cases["service.grants"]["result"]
    assert discovered["exposurePort"] == exposed["port"] == granted["service"]["port"]
    assert cases["network.exposures"]["result"]["exposures"] == [exposed]
    assert listed["granted"] == [granted]
    received = listed["received"][0]
    mapping = cases["service.connect"]["result"]["service"]
    assert received["serviceName"] == mapping["name"] == cases["service.guide"]["result"]["entry"]["name"]
    assert cases["service.disconnect"]["params"]["name"] == mapping["name"]
    assert cases["service.list"]["result"]["services"] == [mapping]
    assert cases["service.revoke"]["params"]["grantId"] == granted["grantId"]


def test_grant_examples_use_an_organization_available_to_the_gui():
    from mobe.core.edge.api.request_catalog.org.examples import ORG_REQUEST_EXAMPLES

    listing = next(item for item in ORG_REQUEST_EXAMPLES if item.method == "org.list")
    grant = next(item for item in SERVICE_EXAMPLES if item.method == "service.grant")
    target = next(case.params["org"] for case in grant.cases if case.kind == "success")
    for case in listing.cases:
        if case.kind == "success":
            rows = case.result["orgs"]
            current = next((row for row in rows if row["current"]), rows[0])
            assert target == current["org"]
