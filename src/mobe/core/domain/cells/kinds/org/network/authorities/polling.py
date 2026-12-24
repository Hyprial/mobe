"""Report one recovery per failed poll, scoped to a login, space and operation.

A failure that needs a new sign-in is reported once per reason and not again
until the operation works or fails for another reason (#2671): no poll can change it, and
a new sign-in clears the history.
"""

from collections.abc import Callable, Iterable

from mobe.identity import MailboxError, MailboxRateLimited, OrgRegistryError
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
    "login-busy", "network-unreachable", "server-error", "response-invalid", "rate-limited", "unauthorized",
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
        self.mailbox_started_at: float | None = None
        self.mailbox_refusal: tuple[float, int | None] | None = None
        self.latest_request_ms: int | None = None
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

    def mailbox_query[T](self, operation: str, call: Callable[[], T]) -> T:
        self.mailbox_started_at = self.clock()
        try:
            return self.query(operation, call)
        except MailboxRateLimited as error:
            self.mailbox_refusal = self.clock(), error.retry_after_ms
            raise

    def note_requests(self, created_at: Iterable[int | None]) -> None:
        self.latest_request_ms = max((value for value in created_at if value is not None), default=None)

    def _elapsed(self, start: float) -> int:
        return max(0, round((self.clock() - start) * 1000))

    def not_due(self) -> None:
        self._outcomes["registry"] = "not-due"

    def run(self, space: str, call: Callable[[str], bool | None], *, mailbox_operation: str = "") -> bool | None:
        self.mailbox_started_at = None
        self.mailbox_refusal = None
        self.latest_request_ms = None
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
            self._report(space, mailbox_operation)
        return result

    def discover[T](self, space: str, call: Callable[[str], T]) -> T | None:
        start = self.clock()
        try:
            result = call(space)
        except Exception as error:
            unresolved = self.pending.setdefault(space, {})
            if "discovery" not in unresolved:
                self._report_failure(unresolved, "discovery", _failure(error), self._elapsed(start))
            return None
        unresolved = self.pending.get(space)
        if unresolved is not None and "discovery" in unresolved:
            incident, _ = unresolved.pop("discovery")
            self._report_outcome("org.request.worker_poll_recovered", "discovery", incident, "executed", self._elapsed(start))
            if not unresolved:
                del self.pending[space]
        return result

    def _report_failure(
        self, unresolved: dict[str, tuple[int, str]], operation: str, failure: dict[str, str], elapsed: int,
    ) -> None:
        relogin = failure["code"] == "NOT_LOGGED_IN"
        state = " ".join(("relogin", *failure.values())) if relogin else "failed"
        if relogin and unresolved.get(operation, (0, ""))[1] == state:
            return
        if operation not in unresolved:
            self.serial += 1
            unresolved[operation] = self.serial, "failed"
        incident = unresolved[operation][0]
        self.log(
            "warn", "org", "org.request.worker_poll_failed",
            incident=incident, operation=operation, elapsedMs=elapsed,
            reloginRequired=relogin, **failure,
        )
        unresolved[operation] = incident, state

    def _report_outcome(self, event: str, operation: str, incident: int, outcome: str, elapsed: int) -> None:
        self.log("info", "org", event, incident=incident, operation=operation, outcome=outcome, elapsedMs=elapsed)

    def _report(self, space: str, mailbox_operation: str) -> None:
        unresolved = self.pending.setdefault(space, {})
        for operation, failure in self._errors.items():
            self._report_failure(unresolved, operation, failure, self._durations[operation])
        for operation, (incident, previous) in list(unresolved.items()):
            if operation in self._errors or operation == "discovery":
                continue
            if mailbox_operation and operation in {"mailbox", "invitation", "device-sync"} and operation != mailbox_operation:
                continue
            outcome = self._outcomes.get(operation, "no-target")
            if outcome == previous or (previous.startswith("relogin ") and outcome != "executed"):
                continue
            if outcome == "executed":
                del unresolved[operation]
                event = "org.request.worker_poll_recovered"
            else:
                unresolved[operation] = incident, outcome
                event = "org.request.worker_poll_skipped"
            self._report_outcome(event, operation, incident, outcome, self._durations.get(operation, 0))
        if not unresolved:
            del self.pending[space]
