"""Report one recovery per failed poll, scoped to a login, space and operation."""

from collections.abc import Callable

from mobe.identity import MailboxError, OrgRegistryError
from mobe.kernel import ipc_errors

_STEPS = {"token", "discovery", "mailbox", "org-registry"}
_CODES = {
    "NOT_LOGGED_IN", "PRINCIPAL_MISMATCH", "MAILBOX_UNAVAILABLE", "MAILBOX_UNAUTHORIZED",
    "MAILBOX_NOT_FOUND", ipc_errors.ORG_REQUESTS_CLOSED, ipc_errors.RATE_LIMITED, "MAILBOX_CAPABILITY_MISSING",
    "MAILBOX_CONFLICT", "ORG_REGISTRY_UNAVAILABLE", "ORG_REGISTRY_UNAUTHORIZED",
    "ORG_REGISTRY_CONFLICT", "ORG_REGISTRY_INVALID_REQUEST",
}
_REASONS = {
    "timeout", "no-login", "no-credential", "identity-changed", "identity-busy", "relogin-required",
    "credential-io", "refresh-refused", "refresh-unanswered", "refresh-incomplete", "issuer-unreachable",
    "network-unreachable", "server-error", "response-invalid", "rate-limited", "unauthorized",
}


def _failure(error: Exception) -> dict[str, str]:
    if isinstance(error, (OrgRegistryError, MailboxError)):
        return {
            "code": error.code if type(error.code) is str and error.code in _CODES else "IDENTITY_ERROR",
            "step": error.step if type(error.step) is str and error.step in _STEPS else "worker",
            "reason": error.detail if type(error.detail) is str and error.detail in _REASONS else "unknown",
        }
    if isinstance(error, TimeoutError):
        return {"code": "TIMEOUT", "step": "worker", "reason": "timeout"}
    return {"code": "UNEXPECTED", "step": "worker", "reason": "unknown"}


class PollHistory:
    """Called by a single poll thread. Only local incident numbers reach the log."""

    def __init__(self, log: Callable[..., None], clock: Callable[[], float]) -> None:
        self.log = log
        self.clock = clock
        self.serial = 0
        self.pending: dict[str, dict[str, tuple[int, str]]] = {}
        self._outcomes: dict[str, str] = {}
        self._errors: dict[str, dict[str, str]] = {}
        self._durations: dict[str, int] = {}
        self._propagating: Exception | None = None

    def query[T](self, operation: str, call: Callable[[], T]) -> T:
        start = self.clock()
        try:
            result = call()
        except Exception as error:
            self._errors[operation] = _failure(error)
            self._propagating = error
            raise
        finally:
            self._durations[operation] = self._elapsed(start)
        self._outcomes[operation] = "executed"
        return result

    def _elapsed(self, start: float) -> int:
        return max(0, round((self.clock() - start) * 1000))

    def not_due(self) -> None:
        self._outcomes["registry"] = "not-due"

    def run(self, space: str, call: Callable[[str], bool | None]) -> bool | None:
        self._outcomes.clear()
        self._errors.clear()
        self._durations.clear()
        start = self.clock()
        try:
            result = call(space)
        except Exception as error:
            if error is not self._propagating:
                self._errors["worker"] = _failure(error)
            result = False
        finally:
            self._propagating = None
        if result is True:
            self._outcomes["worker"] = "executed"
        if self._errors or space in self.pending:
            self._durations["worker"] = self._elapsed(start)
            self._report(space)
        return result

    def _report(self, space: str) -> None:
        unresolved = self.pending.setdefault(space, {})
        for operation, failure in self._errors.items():
            if operation not in unresolved:
                self.serial += 1
                unresolved[operation] = self.serial, "failed"
            incident = unresolved[operation][0]
            self.log(
                "warn", "org", "org.request.worker_poll_failed",
                incident=incident, operation=operation, elapsedMs=self._durations[operation],
                reloginRequired=failure["code"] == "NOT_LOGGED_IN", **failure,
            )
            unresolved[operation] = incident, "failed"
        for operation, (incident, previous) in list(unresolved.items()):
            if operation in self._errors:
                continue
            outcome = self._outcomes.get(operation, "no-target")
            if outcome == previous:
                continue
            if outcome == "executed":
                del unresolved[operation]
                event = "org.request.worker_poll_recovered"
            else:
                unresolved[operation] = incident, outcome
                event = "org.request.worker_poll_skipped"
            self.log(
                "info", "org", event, incident=incident, operation=operation,
                outcome=outcome, elapsedMs=self._durations.get(operation, 0),
            )
        if not unresolved:
            del self.pending[space]
