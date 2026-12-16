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
        assert spec.http_exposed and spec.http_binding.identity.mode == "none"
        assert spec.mutates is (spec.name != "service.grants")
        schema = project_http_params_schema(spec.params_schema, spec.http_binding.params_constraints)
        validator = Draft202012Validator(schema)
        for case in examples.cases:
            params = example_to_json(case)["params"]
            assert validator.is_valid(params) == (case.kind != "invalid-params")
            assert not validator.is_valid({**params, "actor": "untrusted"})
        if spec.name == "service.grant":
            assert {"credential", "note"}.isdisjoint(schema["properties"])
            assert {"credential", "note"} <= spec.params_schema["properties"].keys()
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
