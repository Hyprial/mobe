"""ECMA-262 end-anchor semantics for JSON Schema ``pattern`` across entry points.

Decision record (schema-pattern-end-anchor, 2026-12-11):
- JSON Schema ``pattern`` is an ECMA-262 regular expression where ``$`` matches
  only at the very end of the string. Python's ``re.search`` also matches ``$``
  before one trailing line feed.
- These tests pin the single product validator class (``SchemaValidator``) and
  every validation entry point that consumes it: request catalog params,
  results and error data; HTTP projection; mobile admission; bootstrap
  dispatcher; contract examples; MethodSpec HTTP-constraint examples; and the
  HTTP contract response validator.
- They also verify that on every distinct pattern in the request catalog and
  generated declarations, strings without a trailing line feed receive the
  exact same verdict as plain ``Draft202012Validator``.
"""

from __future__ import annotations

import importlib.util
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from mobe.core.app.application.onboarding.bootstrap.dispatcher import (
    _params_validator as bootstrap_params_validator,
    _refuse as bootstrap_refuse,
    _result_validator as bootstrap_result_validator,
)
from mobe.core.edge.api.request_catalog.mobile.admission import (
    _validator_for as mobile_validator_for,
    project_mobile_params_schema,
)
from mobe.core.edge.api.request_catalog.onboarding.schemas import DEVICE_ID
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY, MethodRegistry
from mobe.kernel.impl.contracts.daemon.page_access.methods import first_schema_error
from mobe.kernel import (
    DaemonRequestError,
    ExampleSpecError,
    HttpBinding,
    IdentityBinding,
    MethodError,
    MethodExample,
    MethodExampleError,
    MethodExampleSet,
    MethodSpec,
    MethodSpecError,
    daemon_request_declarations,
    export_openapi,
    ipc_errors,
    project_http_params_schema,
    validate_method_example_set,
)

ROOT = Path(__file__).resolve().parents[4]
SAMPLES_PATH = ROOT / "contract" / "service-connect" / "device-id-samples.json"
OPENAPI_PATH = ROOT / "contract" / "daemon-request" / "openapi.json"
HTTP_CONTRACT_VALIDATE_PATH = ROOT / "contract" / "http-request" / "validate.py"


def _load_device_id_samples() -> list[dict[str, Any]]:
    return json.loads(SAMPLES_PATH.read_text(encoding="utf-8"))["samples"]


def _trailing_newline_sample() -> str:
    for sample in _load_device_id_samples():
        if sample["label"] == "trailing-newline":
            return str(sample["id"])
    raise AssertionError("trailing-newline sample missing from device-id-samples.json")


def _collect_patterns(value: Any, found: set[str]) -> None:
    if isinstance(value, Mapping):
        pattern = value.get("pattern")
        if isinstance(pattern, str):
            found.add(pattern)
        for child in value.values():
            _collect_patterns(child, found)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_patterns(item, found)


def _valid_onboarding_device_ensure_result(device_id: str) -> dict[str, Any]:
    return {
        "ok": True,
        "operationId": "op-0123456789abcdef",
        "receiptId": "rcpt-0123456789abcdef",
        "identityCommitted": True,
        "deviceReady": True,
        "deviceId": device_id,
        "retryable": False,
    }


def _valid_auth_operation_get_result(device_id: str) -> dict[str, Any]:
    return {
        "ok": True,
        "operation": {
            "operationId": "op-0123456789abcdef",
            "kind": "login",
            "state": "authenticated",
            "owner": "alice",
            "receiptId": "rcpt-0123456789abcdef",
            "verification": None,
            "completion": {
                "stage": "serving",
                "identity": {
                    "mode": "oidc",
                    "issuer": "https://issuer.example.test",
                    "source": "profile",
                },
                "device": {
                    "ready": True,
                    "deviceId": device_id,
                    "keyGeneration": 1,
                    "userKey": {"state": "unbound", "code": "USER_KEY_UNBOUND"},
                    "error": None,
                    "retry": None,
                },
                "failure": None,
            },
        },
    }


def _demo_spec(
    *,
    name: str = "demo.anchor.probe",
    params_properties: dict[str, Any] | None = None,
    result_properties: dict[str, Any] | None = None,
    errors: tuple[MethodError, ...] = (),
    http_binding: HttpBinding | None = None,
) -> MethodSpec:
    props = params_properties or {"deviceId": DEVICE_ID}
    res_props = result_properties or {"ok": {"const": True}}
    return MethodSpec(
        name=name,
        owner="daemon.test",
        mode="unary",
        mutates=False,
        retry="safe",
        audience=("local-operator",),
        params_schema={
            "type": "object",
            "properties": props,
            "required": list(props),
            "additionalProperties": False,
        },
        result_schema={
            "type": "object",
            "properties": res_props,
            "required": list(res_props),
            "additionalProperties": False,
        },
        errors=(
            MethodError(ipc_errors.INVALID_ARGUMENT),
            MethodError(ipc_errors.DAEMON_ERROR),
            *errors,
        ),
        http_exposed=http_binding is not None,
        http_binding=http_binding,
    )


def test_registry_params_rejects_trailing_newline_device_id_sample() -> None:
    sample = _trailing_newline_sample()
    spec = _demo_spec()
    registry = MethodRegistry.from_bindings(
        [(spec, lambda _app, _params, *, trusted_message_origin=None: {"ok": True})]
    )

    with pytest.raises(DaemonRequestError) as baseline_exc:
        registry.invoke(None, spec.name, {"deviceId": "-bad"})
    assert baseline_exc.value.code == ipc_errors.INVALID_ARGUMENT

    with pytest.raises(DaemonRequestError) as newline_exc:
        registry.invoke(None, spec.name, {"deviceId": sample})
    assert newline_exc.value.code == baseline_exc.value.code

    with pytest.raises(DaemonRequestError) as catalog_baseline_exc:
        METHOD_REGISTRY.invoke(None, "auth.operation.get", {"operationId": "-bad-operation-id"})
    assert catalog_baseline_exc.value.code == ipc_errors.INVALID_ARGUMENT

    with pytest.raises(DaemonRequestError) as catalog_newline_exc:
        METHOD_REGISTRY.invoke(
            None, "auth.operation.get", {"operationId": "op-0123456789abcdef\n"}
        )
    assert catalog_newline_exc.value.code == catalog_baseline_exc.value.code


def test_registry_params_rejects_trailing_newline_on_conversations_get_conversation_id() -> None:
    with pytest.raises(DaemonRequestError) as baseline_exc:
        METHOD_REGISTRY.invoke(
            None, "conversations.get", {"conversationId": "not-a-conversation"}
        )
    assert baseline_exc.value.code == ipc_errors.INVALID_ARGUMENT

    trailing = "g." + ("a" * 26) + "\n"
    with pytest.raises(DaemonRequestError) as newline_exc:
        METHOD_REGISTRY.invoke(
            None, "conversations.get", {"conversationId": trailing}
        )
    assert newline_exc.value.code == baseline_exc.value.code


def test_registry_results_rejects_trailing_newline_on_anchored_result_field() -> None:
    sample = _trailing_newline_sample()
    bad_result = _valid_onboarding_device_ensure_result(sample)
    validator = METHOD_REGISTRY._results_validator("onboarding.device.ensure")
    assert not validator.is_valid(bad_result)

    binding = METHOD_REGISTRY.get("onboarding.device.ensure")
    assert binding is not None
    isolated = MethodRegistry.from_bindings(
        [
            (
                binding.spec,
                lambda _app, _params, *, trusted_message_origin=None: bad_result,
            )
        ]
    )
    with pytest.raises(DaemonRequestError) as caught:
        isolated.invoke(
            None,
            "onboarding.device.ensure",
            {"operationKey": "opkey-0123456789abcdef"},
        )
    assert caught.value.code == ipc_errors.DAEMON_ERROR


def test_registry_declared_error_data_rejects_trailing_newline() -> None:
    spec = _demo_spec(
        errors=(
            MethodError(
                ipc_errors.DEVICE_ENSURE_FAILED,
                data_schema={
                    "type": "object",
                    "properties": {"deviceId": DEVICE_ID},
                    "required": ["deviceId"],
                    "additionalProperties": False,
                },
            ),
        ),
    )

    def _raise_bad_data(_app: Any, _params: Mapping[str, Any], *, trusted_message_origin: str | None = None) -> Any:
        raise DaemonRequestError(
            ipc_errors.DEVICE_ENSURE_FAILED,
            "failed",
            {"deviceId": _trailing_newline_sample()},
        )

    registry = MethodRegistry.from_bindings([(spec, _raise_bad_data)])
    with pytest.raises(DaemonRequestError) as caught:
        registry.invoke(None, spec.name, {"deviceId": "device-a"})
    assert caught.value.code == ipc_errors.DAEMON_ERROR


def test_http_projection_rejects_trailing_newline() -> None:
    binding = METHOD_REGISTRY.get("auth.operation.get")
    assert binding is not None
    constraints = (
        binding.spec.http_binding.params_constraints
        if binding.spec.http_binding is not None
        else None
    )
    projected = project_http_params_schema(binding.spec.params_schema, constraints)
    assert first_schema_error(projected, {"operationId": "op-0123456789abcdef"}) is None
    error = first_schema_error(projected, {"operationId": "op-0123456789abcdef\n"})
    assert error is not None
    assert error.validator == "pattern"


def test_mobile_admission_validator_rejects_trailing_newline() -> None:
    binding = METHOD_REGISTRY.get("conversations.history")
    assert binding is not None
    params_schema = project_mobile_params_schema(binding.spec)
    validator = mobile_validator_for(("params", "pattern-anchor-test"), params_schema)
    valid_id = "g." + ("a" * 26)
    assert next(validator.iter_errors({"conversationId": valid_id}), None) is None
    assert (
        next(validator.iter_errors({"conversationId": valid_id + "\n"}), None)
        is not None
    )


def test_bootstrap_dispatcher_validators_reject_trailing_newline() -> None:
    sample = _trailing_newline_sample()
    with pytest.raises(DaemonRequestError) as params_exc:
        bootstrap_refuse(
            bootstrap_params_validator(),
            {"operationId": "op-0123456789abcdef\n"},
            "params",
        )
    assert params_exc.value.code == ipc_errors.INVALID_ARGUMENT

    with pytest.raises(DaemonRequestError) as result_exc:
        bootstrap_refuse(
            bootstrap_result_validator(),
            _valid_auth_operation_get_result(sample),
            "result",
        )
    assert result_exc.value.code == ipc_errors.DAEMON_ERROR


def test_contract_examples_reject_trailing_newline_in_success_and_accept_in_invalid_params() -> None:
    sample = _trailing_newline_sample()
    spec = _demo_spec()
    bad_success = MethodExampleSet(
        method=spec.name,
        cases=(
            MethodExample(
                name="bad-newline",
                kind="success",
                description="trailing newline must not pass",
                params={"deviceId": sample},
                result={"ok": True},
            ),
        ),
        empty_not_applicable="test",
        domain_errors_not_applicable="test",
    )
    with pytest.raises(ExampleSpecError, match="example params must pass the declared schema"):
        validate_method_example_set(spec, bad_success)

    valid_invalid_params = MethodExampleSet(
        method=spec.name,
        cases=(
            MethodExample(
                name="ok",
                kind="success",
                description="valid device id",
                params={"deviceId": "device-a"},
                result={"ok": True},
            ),
            MethodExample(
                name="trailing-newline",
                kind="invalid-params",
                description="trailing newline is schema-invalid",
                params={"deviceId": sample},
                error=MethodExampleError(
                    code=ipc_errors.INVALID_ARGUMENT,
                    message="deviceId does not match pattern",
                ),
            ),
        ),
        empty_not_applicable="test",
        domain_errors_not_applicable="test",
    )
    validate_method_example_set(spec, valid_invalid_params)


def test_method_spec_export_openapi_http_constraints_reject_trailing_newline() -> None:
    spec = _demo_spec(
        name="demo.http.anchor",
        params_properties={"token": {"type": "string"}},
        http_binding=HttpBinding(
            identity=IdentityBinding(mode="none"),
            params_constraints={
                "type": "object",
                "properties": {
                    "token": {"type": "string", "pattern": "^[A-Za-z0-9]+$"}
                },
                "required": ["token"],
            },
        ),
    )
    example_set = MethodExampleSet(
        method=spec.name,
        cases=(
            MethodExample(
                name="trailing-newline-token",
                kind="success",
                description="passes unconstrained IPC schema, fails HTTP constraint",
                params={"token": "abc\n"},
                result={"ok": True},
            ),
            MethodExample(
                name="missing-token",
                kind="invalid-params",
                description="missing required token",
                params={},
                error=MethodExampleError(
                    code=ipc_errors.INVALID_ARGUMENT,
                    message="token is required",
                ),
            ),
        ),
        empty_not_applicable="test",
        domain_errors_not_applicable="test",
    )
    with pytest.raises(MethodSpecError, match="HTTP constraints"):
        export_openapi((spec,), example_sets=(example_set,))


def test_http_contract_validator_rejects_trailing_newline_in_error_code(
    tmp_path: Path,
) -> None:
    spec = importlib.util.spec_from_file_location(
        "http_contract_validate", HTTP_CONTRACT_VALIDATE_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    payload = {
        "schemaVersion": 1,
        "ok": False,
        "requestId": "req-0123456789abcdef",
        "code": "INVALID_ARGUMENT\n",
        "message": "bad",
        "dispatch": "not-dispatched",
    }
    response_file = tmp_path / "response.json"
    response_file.write_text(json.dumps(payload), encoding="utf-8")
    issues = module.validate_response(response_file)
    assert issues


@pytest.mark.parametrize(
    ("pattern", "expected_rewrite", "accepted", "rejected"),
    [
        (r"^abc$", r"^abc\Z", ("abc",), ("abc\n", "abc\n\n", "\nabc", "abcd")),
        (r"^\$$", r"^\$\Z", ("$",), ("$\n", "", "$$", "a")),
        (r"^abc\\$", r"^abc\\\Z", ("abc\\",), ("abc\\\n", "abc", "abc\\\\")),
        (r"^[$]$", r"^[$]\Z", ("$",), ("$\n", "", "a")),
        (r"^[^$\n]+$", r"^[^$\n]+\Z", ("abc",), ("abc\n", "a$b", "$")),
        (r"^[]$]+$", r"^[]$]+\Z", ("]", "$", "]$"), ("]\n", "$\n", "a")),
        (r"^[^]$\n]+$", r"^[^]$\n]+\Z", ("abc",), ("abc\n", "a]b", "a$b")),
        (r"^[\]$]+$", r"^[\]$]+\Z", ("]$", "$", "]"), ("]$\n", "a")),
        (r"^[\\]$", r"^[\\]\Z", ("\\",), ("\\\n", "a")),
        (r"^\[$", r"^\[\Z", ("[",), ("[\n", "a")),
        (r"^foo$|^bar$", r"^foo\Z|^bar\Z", ("foo", "bar"), ("foo\n", "bar\n", "foobar")),
        (r"^(foo$|bar$)$", r"^(foo\Z|bar\Z)\Z", ("foo", "bar"), ("foo\n", "bar\n")),
        (r"abc", r"abc", ("abc", "xxabc", "abc\n", "xxabcyy"), ("ab", "")),
        (r"^abc\Z", r"^abc\Z", ("abc",), ("abc\n", "\nabc")),
        (r"^abc", r"^abc", ("abc", "abc\n", "abcdef"), ("\nabc", "xabc")),
        (r"abc$", r"abc\Z", ("abc", "xxabc", "x\nabc"), ("abc\n", "xxabc\n")),
    ],
)
def test_anchor_rewriting_and_validator_semantics(
    pattern: str,
    expected_rewrite: str,
    accepted: tuple[str, ...],
    rejected: tuple[str, ...],
) -> None:
    from mobe.kernel import SchemaValidator
    from mobe.kernel.impl.contracts.json_schema import (
        compile_ecma_pattern,
        rewrite_end_anchors,
    )

    assert rewrite_end_anchors(pattern) == expected_rewrite
    validator = SchemaValidator({"pattern": pattern})
    for value in accepted:
        assert validator.is_valid(value), f"{pattern!r} should accept {value!r}"
    for value in rejected:
        assert not validator.is_valid(value), f"{pattern!r} should reject {value!r}"

    for non_string in (None, 123, True, [], {}):
        assert validator.is_valid(non_string)

    before = compile_ecma_pattern.cache_info().hits
    compile_ecma_pattern(pattern)
    compile_ecma_pattern(pattern)
    after = compile_ecma_pattern.cache_info().hits
    assert after > before


def test_schema_validator_keeps_library_error_message_shape() -> None:
    from mobe.kernel import SchemaValidator

    pattern = "^[A-Za-z0-9]+$"
    schema = {"type": "string", "pattern": pattern}
    expected_error = next(Draft202012Validator(schema).iter_errors("-bad"))
    actual_error = next(SchemaValidator(schema).iter_errors("-bad"))
    assert actual_error.message == expected_error.message

    newline_error = next(SchemaValidator(schema).iter_errors("abc\n"))
    assert newline_error.message == f"{'abc\n'!r} does not match {pattern!r}"


def test_no_verdict_change_without_trailing_newline_across_all_catalog_patterns() -> None:
    from mobe.kernel import SchemaValidator

    patterns: set[str] = set()
    for spec in METHOD_REGISTRY.specs:
        _collect_patterns(spec.params_schema, patterns)
        _collect_patterns(spec.result_schema, patterns)
        for error in spec.errors:
            if error.data_schema is not None:
                _collect_patterns(error.data_schema, patterns)
        if spec.http_binding is not None and spec.http_binding.params_constraints is not None:
            _collect_patterns(spec.http_binding.params_constraints, patterns)
    _collect_patterns(daemon_request_declarations(), patterns)
    _collect_patterns(json.loads(OPENAPI_PATH.read_text(encoding="utf-8")), patterns)
    assert len(patterns) >= 25

    shared_without_trailing_lf = [
        str(sample["id"])
        for sample in _load_device_id_samples()
        if sample["label"] != "trailing-newline"
    ]
    probes = list(
        dict.fromkeys(
            [
                *shared_without_trailing_lf,
                "",
                "a\nb",
                "abc\ndef",
                "$",
                "abc$",
                "$abc",
                "a$b",
                "abc\r",
                "a\r\nb",
                "0" * 64,
                "a" * 32,
                "g." + ("a" * 26),
                "c." + ("a" * 26),
                "agent:a:b:c",
                "opkey-0123456789abcdef",
                "nodekey:" + ("0" * 64),
                "mobe-org:v2:abc_123",
            ]
        )
    )
    assert all(not probe.endswith("\n") for probe in probes)

    differences: list[tuple[str, str, bool, bool]] = []
    for pattern in sorted(patterns):
        schema = {"type": "string", "pattern": pattern}
        plain = Draft202012Validator(schema)
        product = SchemaValidator(schema)
        for probe in probes:
            plain_verdict = plain.is_valid(probe)
            product_verdict = product.is_valid(probe)
            if plain_verdict != product_verdict:
                differences.append((pattern, probe, plain_verdict, product_verdict))
    assert differences == []
