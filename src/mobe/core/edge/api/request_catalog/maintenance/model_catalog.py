"""Local operator inspection of logical model availability."""

from mobe.error import codes
from mobe.kernel import (
    HttpBinding, IdentityBinding, IdempotencySpec, MethodError, MethodExample,
    MethodExampleError, MethodExampleSet, MethodSpec,
)


_MEMBER = {
    "type": "object", "additionalProperties": False, "required": ["agentId", "member", "reason"],
    "properties": {
        "agentId": {"type": "string", "minLength": 1}, "member": {"type": "string", "minLength": 1},
        "reason": {"enum": ["available", "unbound", "model-not-found", "catalog-unavailable"]},
    },
}
SPEC = MethodSpec(
    name="doctor.model-catalog", owner="daemon.status", http_exposed=True,
    http_binding=HttpBinding(IdentityBinding("none")), idempotency=IdempotencySpec(mode="safe", scope="read-only-query"),
    params_schema={"type": "object", "properties": {}, "additionalProperties": False},
    result_schema={"type": "object", "additionalProperties": False, "required": ["catalog", "members"],
                   "properties": {"catalog": {"enum": ["available", "unavailable"]},
                                  "members": {"type": "array", "items": _MEMBER},
                                  "problem": {"enum": list(codes.MAGPIE_PROBLEMS)}}},
    errors=tuple(MethodError(code) for code in (
        codes.INVALID_ARGUMENT, codes.LOCAL_OPERATOR_REQUIRED,
        codes.SERVICE_UNAVAILABLE, codes.DAEMON_ERROR,
    )),
)
EXAMPLES = MethodExampleSet(method=SPEC.name, cases=(
    MethodExample(name="empty", kind="empty", reason="No owned harness members.", description="Reachable directory.",
                  params={}, result={"catalog": "available", "members": []}),
    MethodExample(name="missing", kind="success", description="A saved selection is absent from the directory.",
                  params={}, result={"catalog": "available", "members": [
                      {"agentId": "a.example", "member": "worker", "reason": "model-not-found"}]}),
    MethodExample(name="not-running", kind="success", description="The first problem to fix in Magpie; absent when there is none.",
                  params={}, result={"catalog": "unavailable", "members": [], "problem": "not-running"}),
    MethodExample(name="extra", kind="invalid-params", description="This check accepts no parameters.",
                  params={"extra": True}, error=MethodExampleError(codes.INVALID_ARGUMENT, "Unexpected parameter.")),
    MethodExample(name="unavailable", kind="domain-error", description="The member inventory cannot be read.",
                  params={}, error=MethodExampleError(codes.SERVICE_UNAVAILABLE, "Member inventory unavailable.")),
))


def inspect_catalog(app, params, *, trusted_message_origin=None):
    from ..model import admit

    admit(app, params, trusted_message_origin=trusted_message_origin)
    return app.model_catalog_report()
