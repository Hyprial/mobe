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
        "reason": {"enum": ["available", "unbound", "model-not-found", "gateway-unavailable"]},
    },
}
SPEC = MethodSpec(
    name="doctor.model-gateway", owner="daemon.status", http_exposed=True,
    http_binding=HttpBinding(IdentityBinding("none")), idempotency=IdempotencySpec(mode="safe", scope="read-only-query"),
    params_schema={"type": "object", "properties": {}, "additionalProperties": False},
    result_schema={"type": "object", "additionalProperties": False, "required": ["gateway", "members"],
                   "properties": {"gateway": {"enum": ["available", "unavailable"]},
                                  "members": {"type": "array", "items": _MEMBER}}},
    errors=tuple(MethodError(code) for code in (
        codes.INVALID_ARGUMENT, codes.CALLER_NOT_AUTHORIZED, codes.SERVICE_UNAVAILABLE, codes.DAEMON_ERROR,
    )),
)
EXAMPLES = MethodExampleSet(method=SPEC.name, cases=(
    MethodExample(name="empty", kind="empty", reason="No owned harness members.", description="Reachable directory.",
                  params={}, result={"gateway": "available", "members": []}),
    MethodExample(name="missing", kind="success", description="A saved selection is absent from the directory.",
                  params={}, result={"gateway": "available", "members": [
                      {"agentId": "a.example", "member": "worker", "reason": "model-not-found"}]}),
    MethodExample(name="extra", kind="invalid-params", description="This check accepts no parameters.",
                  params={"extra": True}, error=MethodExampleError(codes.INVALID_ARGUMENT, "Unexpected parameter.")),
    MethodExample(name="unavailable", kind="domain-error", description="The member inventory cannot be read.",
                  params={}, error=MethodExampleError(codes.SERVICE_UNAVAILABLE, "Member inventory unavailable.")),
))


def inspect_gateway(app, params, *, trusted_message_origin=None):
    from mobe.core.app.interface import model_gateway_report
    from ..model import admit

    admit(app, params, trusted_message_origin=trusted_message_origin)
    return model_gateway_report(app)
