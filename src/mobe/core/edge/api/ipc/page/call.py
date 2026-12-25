"""One call from a page window: what it may ask, who it acts as, what it gets back.

The rules are the page's own (``mobe.kernel.PageMethod``); this module adds only what
belongs to a window.  ``handle`` runs the method and is never reached by a refused call.

An operation belongs to the window that started it: confirming a preview, joining with a
checked invitation, and reading or cancelling a sign-in are refused to every other window.
``onboarding.status`` lists only the sign-ins of the asking window.
A sign-in nobody remembers, as after a restart of the daemon, is reported as unknown.
Other ``operationId`` parameters are chosen by the caller and stay as they are.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from typing import Any

from mobe.kernel import DaemonRequestError, PageAccessError, PageMethod, ipc_errors

from .serve import UNUSABLE
from .sessions import PageSession, PageSessions

_OWNED_OPERATIONS = {
    "auth.operation.get": ipc_errors.AUTH_OPERATION_NOT_FOUND,
    "auth.operation.cancel": ipc_errors.AUTH_OPERATION_NOT_FOUND,
    "org.join.confirm": ipc_errors.INVALID_ARGUMENT,
}
_SIGN_IN_STARTS = {"auth.login.begin", "auth.relogin", "auth.logout"}
_SIGN_IN_READS = {"auth.operation.get", "auth.operation.cancel"}
METHODS_METHOD = "page.methods"
_RESOLVES_ITSELF = "RESTORE_IN_PROGRESS"
_REFUSALS = {
    "identity": ipc_errors.SENDER_NOT_AUTHENTICATED,
    "selector": ipc_errors.CALLER_NOT_AUTHORIZED,
}


def run_page_call(
    name: str, params: Mapping[str, Any], *, session: PageSession, sessions: PageSessions,
    methods: Mapping[str, PageMethod], owner: str | None, actor: str | None, phase: str, epoch: str,
    problem: str | None = None,
    handle: Callable[[str, dict[str, Any]], Any],
) -> Any:
    if name == METHODS_METHOD:
        if params:
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "page.methods takes no parameters")
        return _page_methods(methods, phase=phase, epoch=epoch, problem=problem)
    method = methods.get(name)
    if method is None or method.mode != "unary":
        raise DaemonRequestError(ipc_errors.METHOD_NOT_FOUND, "unknown or unexposed method")
    bound = bind_page_params(method, params, owner=owner, actor=actor)
    foreign = ipc_errors.INVALID_ARGUMENT if method.confirmation == "execute" else _OWNED_OPERATIONS.get(name)
    if foreign is not None and not sessions.owns(session, bound.get("operationId")):
        if name in _SIGN_IN_READS and not sessions.remembered(bound.get("operationId")):
            raise DaemonRequestError(
                ipc_errors.SUBMIT_OUTCOME_UNKNOWN, "the outcome is unknown; look at who is signed in",
            )
        raise DaemonRequestError(foreign, "this window did not start that operation")
    target = method.user_target(bound)
    if target is not None and not _known_user(methods.get("targets"), target, handle):
        raise DaemonRequestError(ipc_errors.TARGET_UNRESOLVED, "no verified remote user target")
    try:
        result = handle(name, bound)
    except (NameError, ImportError):
        raise
    except Exception as error:  # noqa: BLE001 - only declared codes and details reach a page
        raise _published_error(method, error) from error
    operation = result.get("operationId") if isinstance(result, Mapping) else None
    sign_in = name in _SIGN_IN_STARTS
    if isinstance(operation, str) and (sign_in or method.confirmation == "preview" or name == "org.join.preview"):
        sessions.started(session, operation, sign_in=sign_in)
    if name == "onboarding.status" and isinstance(result, Mapping) and isinstance(result.get("operations"), list):
        result = {**result, "operations": [
            item for item in result["operations"] if sessions.owns(session, item.get("operationId"))
        ]}
    try:
        return method.publish(result)
    except PageAccessError as refused:
        raise DaemonRequestError(
            ipc_errors.DAEMON_ERROR, "the daemon returned a result outside its declared shape; it may have been carried out",
        ) from refused


def bind_page_params(
    method: PageMethod, params: Mapping[str, Any], *, owner: str | None, actor: str | None,
) -> dict[str, Any]:
    """The checked parameters of a call or a stream that is ready to start."""

    if not method.ready:
        raise DaemonRequestError(
            ipc_errors.DAEMON_NOT_READY, "method is not ready", {"reason": method.reason or "HTTP_NOT_READY"},
        )
    try:
        return method.bind_params(params, owner=owner, actor=actor)
    except PageAccessError as refused:
        raise DaemonRequestError(
            _REFUSALS.get(refused.kind, ipc_errors.INVALID_ARGUMENT),
            f"{method.name} was refused ({refused.kind}): {'/'.join(refused.fields) or '<root>'}",
        ) from refused


def _page_methods(
    methods: Mapping[str, PageMethod], *, phase: str, epoch: str, problem: str | None,
) -> dict[str, Any]:
    """What this window may call now.

    ``settling`` says that some method becomes ready without anybody doing anything, so the
    window asks again only then; the state alone also covers methods that need a sign-in or
    never become ready in this phase.  A stream is listed and not callable: this entry has no
    stream yet.  A ``problem`` ends that: nothing will settle by itself.
    """

    entries = [
        {
            "name": method.name, "callable": method.ready and method.mode == "unary", "state": method.state,
            "mutates": method.mutates, "timeoutSeconds": method.timeout_seconds,
            "reason": method.reason or (None if method.mode == "unary" else "PAGE_STREAM_UNAVAILABLE"),
            **({"mode": method.mode} if method.mode != "unary" else {}),
        }
        for _name, method in sorted(methods.items())
    ]
    digest = hashlib.sha256(json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {
        "phase": phase, "daemonEpoch": epoch, "catalogDigest": f"sha256:{digest}",
        "settling": problem is None and any(entry["reason"] == _RESOLVES_ITSELF for entry in entries),
        "problem": problem, "methods": entries,
    }


def _known_user(targets: PageMethod | None, target: str, handle: Callable[[str, dict[str, Any]], Any]) -> bool:
    if targets is None or not targets.ready:
        return False
    try:
        return targets.names_remote_user(handle("targets", {"kind": "user"}), target)
    except DaemonRequestError:
        return False


def _published_error(method: PageMethod, error: Exception) -> DaemonRequestError:
    """Only a declared code and declared details reach a page."""

    code = str(getattr(error, "code", ipc_errors.DAEMON_ERROR))
    if not any(item.get("code") == code for item in method.errors):
        return DaemonRequestError(ipc_errors.DAEMON_ERROR, UNUSABLE)
    return DaemonRequestError(
        code, "the daemon refused the request", method.error_data(code, getattr(error, "data", None)),
    )


__all__ = ["bind_page_params", "run_page_call"]
