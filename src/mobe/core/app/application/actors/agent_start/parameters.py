# Decision record (credential-method retirement, 2026-12-09, coordinator rule):
# - A pure parameter error (INVALID_ARGUMENT) is answered before the model
#   binding check. lifecycle.start pinned the binding first, so an unbound
#   agent hid its parameter errors behind MODEL_CONFIGURATION_INCOMPLETE.
# - lifecycle.start now runs these refusals, the preflight sessionRef
#   requirement and the effort conversion before pin. None of them needs the
#   binding, and pin reads only the name, harness, member, model and session
#   ref, which they leave alone. The effort conversion and the sessionRef
#   requirement stay in lifecycle_ops because their imports are baselined
#   there.
# - lifecycle.resume.preflight still skips these two refusals: it used to
#   return before reaching them.
"""Start refusals that lifecycle.start answers before it pins the model binding."""

from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors


def refuse_start_parameter_errors(
    spec: HarnessLaunchSpec, params: dict, *, owner: str
) -> None:
    """Refuse a foreign pinned owner, and a switch that carries no session to keep."""

    if spec.pinned_owner is not None and spec.pinned_owner != owner:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            "start cannot create a foreign-owner entity; use transfer receive",
        )
    if params.get("replaceInteractive") is True and (
        "sessionRef" not in params or spec.session_ref is None
    ):
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            "replaceInteractive requires sessionRef; a switch must preserve the conversation",
        )
