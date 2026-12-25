# Decision record (E2E-034 org network membership staging acceptance, 2026-12-11):
# - Holds the reusable daemon IPC, reachability probe (org.fetch neighbors
#   and fresh-TCP EchoBackend), org.request join, org.leave preview/confirm,
#   and authority-sweep wait helpers for
#   docs/design/org-network-staging-handoff-2026-12-11.md
#   ("N1：加入前互不可达，加入后互通", "N2：退组后不可达，authority 端撤销")
#   so each file stays well under the 1000-line structural limit.
# - Uses the exact sweep period constant 30.0 s cited from
#   src/mobe/core/app/application/netendpoints/forwarding.py
#   (_ORG_LEAVE_INTERVAL_SECONDS) without importing product internals, and
#   pins MEMBER_ROSTER_REFRESH_SECONDS = 60.0 to match the sidecar membership
#   refresh ticker in sidecar/mobe-tailcat/internal/membership/runtime.go
#   (verified by test) so member-to-member pre-probes wait 90.0 s
#   (MEMBER_ROSTER_REFRESH_SECONDS + PROBE_WINDOW_SECONDS).
# - orgfs.read declares "unknown-doc" as its sole document-not-found error
#   code in ORGFS_ERROR_CODES
#   (src/mobe/core/edge/adapters/storage/replicated_spaces/api.py, exposed via
#   daemon_catalog()); leave_record_present treats only "unknown-doc" as
#   absent and lets every other RequestPortError propagate as a probe error.
# - expose_and_connect_echo creates root/echo-<service_name> with mode 0o700
#   before constructing EchoBackend (whose Unix socket binds inside that
#   directory), and converts any directory or backend startup OSError into a
#   secret-free ScenarioFailure (code=ECHO_BACKEND_UNAVAILABLE,
#   stage=<directory|backend> errno=<NAME|none|[redacted]>) without ever
#   including filesystem paths.
# - org.create answers SUBMIT_OUTCOME_UNKNOWN with the original code and cause
#   in its message when it stops after the save, and the CLI adds a retry hint
#   with the spaceId. create_stop_cause removes both, so the registry stop rule
#   reads the cause. CREATE_STOP_CODES are the codes that org.create does not
#   declare for a registry or storage failure after the registry claim; before
#   the saved answer existed the daemon folded them, and they still stop a run.
#   Any other undeclared code (a local runtime or operating system error) says
#   nothing about the registry, and the saved answer now carries it as its own
#   code, so it is an ordinary create failure and does not stop a run.
"""Daemon operations, reachability probes, and leave/sweep helpers for E2E-034."""

from __future__ import annotations

import inspect
import re
import runpy
import secrets
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from mobe.kernel import RequestPortError, daemon_request_once, ipc_errors

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _daemon_runner import IsolatedDaemon, free_tcp_endpoint  # noqa: E402
from _org_network_membership_auth import (  # noqa: E402
    LoggedInIdentity, RegistryFatalFailure, RegistryOutcomeUnknown,
    ScenarioFailure, TeardownOutcomeUnknown,
    inspect_local_membership_state, read_authority_member_state, reap_bootstrap_daemon,
)
from _org_network_membership_unexpected import sanitize_errno  # noqa: E402
from _service_grant_fixture import (  # noqa: E402
    EchoBackend,
    free_port_from_endpoint,
    probe_echo,
)

AUTHORITY_SWEEP_PERIOD_SECONDS = 30.0
SWEEP_WINDOW_SECONDS = 60.0
ADDRESS_WAIT_SECONDS = 45.0
PROBE_WINDOW_SECONDS = 30.0
MEMBER_ROSTER_REFRESH_SECONDS = 60.0
MEMBER_PROBE_WINDOW_SECONDS = MEMBER_ROSTER_REFRESH_SECONDS + PROBE_WINDOW_SECONDS
PREJOIN_UNREACHABLE_HOLD_SECONDS = 10.0
POSTLEAVE_CONSECUTIVE_CLEAN_REQUIRED = 3
REQUEST_JOIN_WINDOW_SECONDS = 90.0
SERVICE_WAIT_SECONDS = 60.0
LEAVE_CONFIRM_TIMEOUT_SECONDS = 60.0
ORGFS_NOT_FOUND_CODE = "unknown-doc"

TAILCAT = runpy.run_path(str(Path(__file__).with_name("run-tailcat-org-invite-join.py")))


class ScenarioTimeout(RuntimeError):
    """The runner's outer deadline expired; never caught as a segment failure."""

    def __init__(
        self,
        message: str,
        *,
        step: str = "deadline",
        item: str = "overall",
        code: str = "OVERALL_TIMEOUT",
        detail: str = "",
    ) -> None:
        super().__init__(message)
        self.step = step
        self.item = item
        self.code = code
        self.detail = detail


def held_connection_closed_outcome(outcome: str) -> bool:
    """Accept only echo_outcome's closed-peer value ('closed'); timeout/error are not closure."""

    return outcome == "closed"


def elapsed_since(started: float) -> float:
    return round(max(0.0, time.monotonic() - started), 3)


E2_REGISTRY_SERVER_ERROR_MESSAGE = "organization registry failed (ORG_REGISTRY_UNAVAILABLE: server-error)"
REGISTRY_TOUCHING_ORG_METHODS = frozenset({
    "org.create", "org.request_policy.set", "org.request", "org.leave", "org.remove", "org.delete",
})


CREATE_STOP_CODES = frozenset({
    ipc_errors.DAEMON_ERROR, ipc_errors.IDENTITY_CONFLICT, ipc_errors.IDENTITY_UNBOUND, ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
})
_CREATE_CLI_HINT = re.compile(r" \(to repeat this create, add --space-id [0-9a-f-]{36}\)")
_CREATE_STOPPED = re.compile(
    r"The organization (?:was|may have been) saved, but creation did not finish "
    r"\((?P<code>[\w-]+)(?:: (?P<cause>.*))?\)\. Repeat with the same spaceId, name and parent\.", re.DOTALL,
)


def create_stop_cause(error: BaseException) -> BaseException:
    """Return the org.create error that the saved answer and the CLI retry hint are wrapped around."""

    if not isinstance(error, RequestPortError):
        return error
    message, data = str(error), error.data
    hint = _CREATE_CLI_HINT.search(message)
    if hint is not None and hint.end() == len(message):
        message = message[:hint.start()]
        if isinstance(data, Mapping):
            data = {key: value for key, value in data.items() if key != "spaceId"} or None
    stopped = _CREATE_STOPPED.fullmatch(message) if error.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN else None
    if stopped is None:
        return RequestPortError(error.code, message, data)
    code, cause = stopped["code"], stopped["cause"] or ""
    if code in CREATE_STOP_CODES and cause != E2_REGISTRY_SERVER_ERROR_MESSAGE:
        return RequestPortError(ipc_errors.DAEMON_ERROR, "org.create handler raised an undeclared error code")
    return RequestPortError(code, cause)


def is_daemon_registry_fatal(error: BaseException) -> bool:
    """Return True only for fatal registry errors or E2's exact locally authored DAEMON_ERROR wrapper."""

    if isinstance(error, RegistryFatalFailure) or getattr(error, "stop_run", False) is True:
        return True
    if isinstance(error, RequestPortError):
        if error.code in ("ORG_REGISTRY_UNAVAILABLE", "REGISTRY_UNAVAILABLE"):
            return True
        if error.code == "DAEMON_ERROR" and str(error) == E2_REGISTRY_SERVER_ERROR_MESSAGE:
            return True
    return False


def is_folded_registry_org_error(error: BaseException, *, method: str | None) -> bool:
    """Return True only for exact dispatcher-folded DAEMON_ERROR or E1 org-registry-claim unavailable."""

    if not isinstance(error, RequestPortError) or method not in REGISTRY_TOUCHING_ORG_METHODS:
        return False
    if error.code == "DAEMON_ERROR" and error.data is None and str(error) == f"{method} handler raised an undeclared error code":
        return True
    return (
        method == "org.create"
        and error.code == "unavailable"
        and isinstance(error.data, Mapping)
        and error.data.get("leg") == "org-registry-claim"
    )


def raise_if_daemon_registry_fatal(
    error: BaseException, *, step: str, item: str, method: str | None = None, in_teardown: bool = False,
) -> None:
    """Raise a sanitized stop-run error for fatal registry or exact folded/ambiguous org RPC failures."""

    if getattr(error, "stop_run", False) is True:
        if in_teardown and getattr(error, "stop_reason", None) == "registry_outcome_unknown":
            raise TeardownOutcomeUnknown(
                "teardown org RPC outcome unknown", step=step, item=item, code="TEARDOWN_OUTCOME_UNKNOWN",
            ) from None
        raise error
    if method == "org.create":
        error = create_stop_cause(error)
    if is_daemon_registry_fatal(error):
        raise RegistryFatalFailure(
            "staging org-registry unavailable during daemon request", step=step, item=item, code="ORG_REGISTRY_UNAVAILABLE",
        ) from None
    if is_folded_registry_org_error(error, method=method):
        if in_teardown:
            raise TeardownOutcomeUnknown(
                "teardown org RPC outcome unknown after folded daemon error", step=step, item=item, code="TEARDOWN_OUTCOME_UNKNOWN",
            ) from None
        raise RegistryOutcomeUnknown(
            "org RPC registry outcome unknown", step=step, item=item, code="REGISTRY_OUTCOME_UNKNOWN",
        ) from None


def is_confirmed_delete_result(result: Any, *, expected_operation_id: str | None = None) -> bool:
    """Return True only for a complete, confirmed org.delete result echoing expected_operation_id."""

    if not isinstance(result, Mapping) or result.get("ok") is False:
        return False
    if result.get("phase") != "complete" or result.get("confirmed") is not True:
        return False
    if expected_operation_id is not None and result.get("operationId") != expected_operation_id:
        return False
    return True


def daemon_request(
    daemon: IsolatedDaemon, method: str, params: dict[str, Any], *, timeout: float = 20.0,
) -> dict[str, Any]:
    try:
        result = daemon_request_once(method, params, socket_path=daemon.root / "state" / "daemon.sock", timeout=timeout)
    except RequestPortError as error:
        raise_if_daemon_registry_fatal(error, step="daemon-request", item=method, method=method)
        raise
    if not isinstance(result, dict):
        raise ScenarioFailure(f"{method} returned non-object", step="ipc", item=method, code="INVALID_RESPONSE")
    return result


def wait_until(
    description: str,
    probe: Callable[[], Any],
    accept: Callable[[Any], bool],
    *,
    timeout: float,
    step: str,
    item: str,
    code: str = "TIMEOUT",
) -> Any:
    deadline = time.monotonic() + timeout
    last_value: Any = None
    while time.monotonic() < deadline:
        try:
            last_value = probe()
        except ScenarioTimeout:
            raise
        except (
            RequestPortError,
            ipc_errors.TransientDaemonError,
            AssertionError,
            OSError,
            subprocess.SubprocessError,
        ):
            last_value = None
        else:
            if accept(last_value):
                return last_value
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.5, remaining))
    raise ScenarioFailure(f"{description} timed out", step=step, item=item, code=code)


def _org_context_markdown(publisher: str, version: int) -> str:
    return (
        "# Org context\n\n"
        "E2E-034 reachability challenge.\n\n"
        "```yaml\n"
        "meta:\n"
        f"  version: {version}\n"
        "  issued_at: 2026-12-11\n"
        f"  publisher: {publisher}\n"
        "lines:\n"
        "  - {line: probe, owner: probe}\n"
        "members: []\n"
        "routing: []\n"
        "norms:\n"
        "  autonomy: [x]\n"
        "  escalation: y\n"
        "  etiquette: z\n"
        "residents: []\n"
        "```\n"
    )


class ProbeCounter:
    """Monotonic challenge version and random publisher nonce generator."""

    def __init__(self) -> None:
        self._version = 1

    def next_nonce(self) -> tuple[str, int]:
        self._version += 1
        return f"probe-{secrets.token_hex(8)}", self._version


def _seed_probe_context(daemon: IsolatedDaemon, publisher: str, version: int) -> None:
    seed_path = daemon.root / f"probe-context-{version}.md"
    seed_path.write_text(_org_context_markdown(publisher, version), encoding="utf-8")
    result = daemon.command("org", "context", "import", str(seed_path), "--force", "--json")
    if result.get("ok") is not True or result.get("adopted") is not True:
        raise ScenarioFailure(
            "failed to adopt org-context challenge",
            step="probe",
            item="org.context.import",
            code="PROBE_SEED_FAILED",
        )


def _fetch_neighbors_once(daemon: IsolatedDaemon, *, timeout_seconds: float = 2.0) -> dict[str, Any]:
    return daemon_request(
        daemon,
        "org.fetch",
        {"timeoutSeconds": timeout_seconds, "requestMode": "neighbors"},
        timeout=timeout_seconds + 10.0,
    )


def probe_neighbors_reachable(
    sender: IsolatedDaemon,
    receiver: IsolatedDaemon,
    counter: ProbeCounter,
    *,
    timeout: float,
    step: str,
    item: str,
) -> dict[str, Any]:
    """Prove receiver fetches sender's fresh random org-context challenge over the mesh."""

    publisher, version = counter.next_nonce()
    _seed_probe_context(sender, publisher, version)

    def _matches(result: Any) -> bool:
        if not isinstance(result, dict):
            return False
        candidates = result.get("candidates")
        if not isinstance(candidates, list):
            return False
        return any(
            isinstance(cand, dict)
            and cand.get("source") == sender.node_id
            and cand.get("publisher") == publisher
            and cand.get("version") == version
            for cand in candidates
        )

    started = time.monotonic()
    wait_until(
        f"{item} neighbors probe",
        lambda: _fetch_neighbors_once(receiver, timeout_seconds=2.0),
        _matches,
        timeout=timeout,
        step=step,
        item=item,
        code="PROBE_UNREACHABLE",
    )
    return {"reachable": True, "elapsedSeconds": elapsed_since(started)}


def probe_neighbors_unreachable(
    sender: IsolatedDaemon,
    receiver: IsolatedDaemon,
    counter: ProbeCounter,
    *,
    window_seconds: float,
    step: str,
    item: str,
    require_settled_unreachable: bool = False,
    hold_seconds: float = PREJOIN_UNREACHABLE_HOLD_SECONDS,
    poll_interval: float = 0.5,
    seed_fn: Callable[[IsolatedDaemon, str, int], None] | None = None,
    fetch_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Verify sender->receiver org.fetch neighbors returns clean unmatched answers.

    Pre-join mode polls for a fixed hold period requiring every answer to be
    clean (no exception, unmatched, receivedCount == 0). Post-leave mode
    requires POSTLEAVE_CONSECUTIVE_CLEAN_REQUIRED consecutive clean answers
    within window_seconds; any exception or match resets the counter.
    """

    seed = seed_fn or _seed_probe_context
    fetch = fetch_fn or _fetch_neighbors_once
    publisher, version = counter.next_nonce()
    try:
        seed(sender, publisher, version)
    except ScenarioTimeout:
        raise
    except ScenarioFailure:
        raise
    except (
        RequestPortError,
        ipc_errors.TransientDaemonError,
        OSError,
        subprocess.SubprocessError,
        AssertionError,
    ):
        raise ScenarioFailure(
            f"{item} probe seed failed",
            step=step,
            item=item,
            code="PROBE_ERROR",
        ) from None

    started = time.monotonic()

    def _is_clean_unreachable(result: Mapping[str, Any]) -> bool:
        received_count = result.get("receivedCount")
        if received_count != 0:
            return False
        candidates = result.get("candidates")
        if not isinstance(candidates, list):
            return candidates is None
        return not any(
            isinstance(cand, dict)
            and cand.get("source") == sender.node_id
            and cand.get("publisher") == publisher
            for cand in candidates
        )

    if require_settled_unreachable:
        deadline = started + window_seconds
        consecutive_clean = 0
        had_any_clean = False
        saw_reachable = False
        while True:
            try:
                result = fetch(receiver, timeout_seconds=2.0)
            except ScenarioTimeout:
                raise
            except (
                RequestPortError,
                ipc_errors.TransientDaemonError,
                OSError,
                subprocess.SubprocessError,
                AssertionError,
            ):
                consecutive_clean = 0
            else:
                if not isinstance(result, Mapping):
                    consecutive_clean = 0
                elif _is_clean_unreachable(result):
                    had_any_clean = True
                    consecutive_clean += 1
                    if consecutive_clean >= POSTLEAVE_CONSECUTIVE_CLEAN_REQUIRED:
                        return {
                            "reachable": False,
                            "consecutiveClean": consecutive_clean,
                            "elapsedSeconds": elapsed_since(started),
                        }
                else:
                    saw_reachable = True
                    consecutive_clean = 0
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(poll_interval, remaining))
        if not had_any_clean and not saw_reachable:
            raise ScenarioFailure(
                f"{item} probe never returned a clean answer",
                step=step,
                item=item,
                code="PROBE_ERROR",
            )
        raise ScenarioFailure(
            f"{item} remained reachable after disconnect",
            step=step,
            item=item,
            code="STILL_REACHABLE",
        )

    hold_deadline = started + min(hold_seconds, window_seconds)
    clean_answers = 0
    while True:
        try:
            result = fetch(receiver, timeout_seconds=2.0)
        except ScenarioTimeout:
            raise
        except (
            RequestPortError,
            ipc_errors.TransientDaemonError,
            OSError,
            subprocess.SubprocessError,
            AssertionError,
        ):
            raise ScenarioFailure(
                f"{item} probe failed during pre-join hold",
                step=step,
                item=item,
                code="PROBE_ERROR",
            ) from None
        if not isinstance(result, Mapping):
            raise ScenarioFailure(
                f"{item} probe returned non-object",
                step=step,
                item=item,
                code="PROBE_ERROR",
            )
        if not _is_clean_unreachable(result):
            raise ScenarioFailure(
                f"{item} unexpectedly reachable",
                step=step,
                item=item,
                code="UNEXPECTEDLY_REACHABLE",
            )
        clean_answers += 1
        remaining = hold_deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(poll_interval, remaining))
    return {
        "reachable": False,
        "cleanAnswers": clean_answers,
        "elapsedSeconds": elapsed_since(started),
    }


def assert_no_peer_state(
    daemon: IsolatedDaemon,
    *,
    step: str,
    item: str,
) -> dict[str, Any]:
    """Assert org.list empty, unfiltered roster empty, 0 assigned slots, 0 candidates."""

    orgs_result = daemon_request(daemon, "org.list", {})
    orgs = orgs_result.get("orgs")
    if not isinstance(orgs, list) or len(orgs) != 0:
        raise ScenarioFailure(
            f"{item} org.list is not empty",
            step=step,
            item=f"{item}.org.list",
            code="ORG_LIST_NON_EMPTY",
        )
    state = inspect_local_membership_state(daemon.root / "home", daemon.ps())
    if state["tailnetCount"] != 0 or state["rosterPresent"]:
        raise ScenarioFailure(
            f"{item} membership roster is not empty",
            step=step,
            item=f"{item}.roster",
            code="ROSTER_NON_EMPTY",
        )
    if state["assignedSlotCount"] != 0 or state["candidateCount"] != 0:
        raise ScenarioFailure(
            f"{item} has unexpected assigned slots or candidates",
            step=step,
            item=f"{item}.slots",
            code="SLOTS_NON_EMPTY",
        )
    return state


def join_via_org_request(
    joiner: IsolatedDaemon,
    address: str,
    *,
    timeout: float = REQUEST_JOIN_WINDOW_SECONDS,
) -> tuple[bool, dict[str, Any] | None, str | None]:
    """Run normal org.request polling until joined or rejected with a public code."""

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = daemon_request(joiner, "org.request", {"address": address}, timeout=60.0)
            return True, result, None
        except RequestPortError as error:
            raise_if_daemon_registry_fatal(error, step="join", item="org.request", method="org.request")
            code = error.code or "UNCLASSIFIED"
            if code in ("REQUEST_PENDING", "RATE_LIMITED"):
                delay_ms = 2000
                data = getattr(error, "data", None)
                if isinstance(data, Mapping) and isinstance(data.get("retryAfterMs"), int):
                    delay_ms = data["retryAfterMs"]
                sleep_s = max(0.5, min(10.0, delay_ms / 1000.0))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False, None, code
                time.sleep(min(sleep_s, remaining))
                continue
            return False, None, code
        except ipc_errors.TransientDaemonError as error:
            code = error.code or "TRANSIENT"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False, None, code
            time.sleep(min(1.0, remaining))
    return False, None, "REQUEST_TIMEOUT"


def leave_preview_and_confirm(
    daemon: IsolatedDaemon,
    org: str,
    *,
    step: str,
    request_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute org.leave preview then confirmed org.leave and validate receipt."""

    call = request_fn or daemon_request
    try:
        preview = call(
            daemon, "org.leave", {"org": org}, timeout=LEAVE_CONFIRM_TIMEOUT_SECONDS,
        )
    except RequestPortError as error:
        raise_if_daemon_registry_fatal(error, step=step, item="org.leave.preview", method="org.leave")
        raise ScenarioFailure(
            f"{step} org.leave preview failed",
            step=step,
            item="org.leave.preview",
            code=error.code or "LEAVE_PREVIEW_FAILED",
        ) from None

    if preview.get("phase") != "pending-confirmation":
        raise ScenarioFailure(
            f"{step} org.leave preview did not return pending-confirmation",
            step=step,
            item="org.leave.preview.phase",
            code="LEAVE_PREVIEW_PHASE",
        )
    operation_id = preview.get("operationId")
    device_ids = preview.get("deviceIds")
    if not isinstance(operation_id, str) or not operation_id or not isinstance(device_ids, list):
        raise ScenarioFailure(
            f"{step} org.leave preview missing operationId or deviceIds",
            step=step,
            item="org.leave.preview.operationId",
            code="LEAVE_PREVIEW_INVALID",
        )

    try:
        receipt = call(
            daemon,
            "org.leave",
            {
                "org": org,
                "confirmed": True,
                "operationId": operation_id,
                "deviceIds": device_ids,
            },
            timeout=LEAVE_CONFIRM_TIMEOUT_SECONDS,
        )
    except RequestPortError as error:
        raise_if_daemon_registry_fatal(error, step=step, item="org.leave.confirm", method="org.leave")
        raise ScenarioFailure(
            f"{step} org.leave confirm failed",
            step=step,
            item="org.leave.confirm",
            code=error.code or "LEAVE_CONFIRM_FAILED",
        ) from None

    if receipt.get("phase") != "complete":
        raise ScenarioFailure(
            f"{step} org.leave confirm did not complete",
            step=step,
            item="org.leave.confirm.phase",
            code="LEAVE_INCOMPLETE",
        )
    if receipt.get("tailnetUnchanged") is not False:
        raise ScenarioFailure(
            f"{step} org.leave returned tailnetUnchanged!=false",
            step=step,
            item="tailnetUnchanged",
            code="TAILNET_UNCHANGED_TRUE",
        )
    if not isinstance(receipt.get("operationId"), str) or not receipt["operationId"]:
        raise ScenarioFailure(
            f"{step} org.leave missing operationId",
            step=step,
            item="operationId",
            code="MISSING_OPERATION_ID",
        )
    return {
        "phase": "complete",
        "tailnetUnchanged": False,
        "hasOperationId": True,
    }


def leave_record_present(
    daemon: IsolatedDaemon,
    space_id: str,
    member_owner: str,
    *,
    request_fn: Callable[..., dict[str, Any]] | None = None,
) -> bool:
    """Check via public orgfs.read whether directory/leaves/<owner>.json exists.

    Treats only the declared not-found code ('unknown-doc') as absent; any
    other RequestPortError propagates so callers treat it as a probe error.
    """

    call = request_fn or daemon_request
    path = f"directory/leaves/{member_owner}.json"
    try:
        call(daemon, "orgfs.read", {"spaceId": space_id, "path": path}, timeout=10.0)
        return True
    except RequestPortError as error:
        if error.code == ORGFS_NOT_FOUND_CODE:
            return False
        raise


def wait_leave_record_present(
    daemon: IsolatedDaemon,
    space_id: str,
    member_owner: str,
    *,
    timeout: float = PROBE_WINDOW_SECONDS,
    step: str,
    item: str,
    request_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Positive control: confirm directory/leaves/<owner>.json is readable on daemon."""

    started = time.monotonic()
    wait_until(
        f"{item} leave record presence",
        lambda: leave_record_present(daemon, space_id, member_owner, request_fn=request_fn),
        lambda present: present is True,
        timeout=timeout,
        step=step,
        item=item,
        code="LEAVE_RECORD_NOT_PUBLISHED",
    )
    return {
        "leaveRecordPresent": True,
        "elapsedSeconds": elapsed_since(started),
    }


def expose_and_connect_echo(
    root: Path,
    server_daemon: IsolatedDaemon,
    client_daemon: IsolatedDaemon,
    client_identity: LoggedInIdentity,
    org: str,
    service_name: str,
    *,
    step: str,
) -> tuple[EchoBackend, int, int]:
    """Expose a loopback EchoBackend on server_daemon and connect client_daemon."""

    backend_dir = root / f"echo-{service_name}"
    try:
        backend_dir.mkdir(mode=0o700, exist_ok=True)
    except OSError as error:
        raise ScenarioFailure(
            "echo backend unavailable",
            step=step,
            item=f"{service_name}.echo-backend",
            code="ECHO_BACKEND_UNAVAILABLE",
            detail=f"stage=directory errno={sanitize_errno(error.errno)}",
        ) from None
    try:
        backend = EchoBackend(backend_dir)
    except OSError as error:
        raise ScenarioFailure(
            "echo backend unavailable",
            step=step,
            item=f"{service_name}.echo-backend",
            code="ECHO_BACKEND_UNAVAILABLE",
            detail=f"stage=backend errno={sanitize_errno(error.errno)}",
        ) from None
    remote_port = free_port_from_endpoint(free_tcp_endpoint())
    try:
        exposed = daemon_request(
            server_daemon,
            "network.expose",
            {
                "port": remote_port,
                "target": backend.target,
                "proxyProtocol": "v2",
            },
            timeout=20.0,
        )
        if not isinstance(exposed.get("exposure"), dict):
            raise ScenarioFailure(
                "network.expose returned no exposure",
                step=step,
                item="network.expose",
                code="EXPOSE_FAILED",
            )
        daemon_request(
            server_daemon,
            "service.grant",
            {
                "org": org,
                "port": remote_port,
                "device": f"{client_identity.owner}/{client_identity.device_id}",
                "name": service_name,
                "protocol": "tcp",
            },
            timeout=20.0,
        )
        wait_until(
            f"{service_name} service guide",
            lambda: daemon_request(client_daemon, "service.guide", {"name": service_name}),
            lambda res: isinstance(res, dict)
            and isinstance(res.get("entry"), dict)
            and res["entry"].get("remotePort") == remote_port,
            timeout=SERVICE_WAIT_SECONDS,
            step=step,
            item=f"{service_name}.guide",
            code="SERVICE_GUIDE_TIMEOUT",
        )
        connected = daemon_request(client_daemon, "service.connect", {"name": service_name}, timeout=20.0)
        svc = connected.get("service") if isinstance(connected.get("service"), dict) else {}
        local_port = svc.get("localPort")
        if not isinstance(local_port, int) or local_port <= 0:
            raise ScenarioFailure(
                "service.connect returned no localPort",
                step=step,
                item=f"{service_name}.connect",
                code="SERVICE_CONNECT_FAILED",
            )
        challenge = f"e2e-034-{secrets.token_hex(8)}".encode()
        wait_until(
            f"{service_name} fresh TCP echo challenge",
            lambda: probe_echo(local_port, challenge),
            lambda outcome: outcome == "echo",
            timeout=PROBE_WINDOW_SECONDS,
            step=step,
            item=f"{service_name}.echo",
            code="TCP_PROBE_FAILED",
        )
        return backend, remote_port, local_port
    except BaseException:
        backend.close()
        raise


def _command_supports_exits(command_fn: Any) -> bool:
    try:
        params = inspect.signature(command_fn).parameters
    except (TypeError, ValueError):
        return True
    return "exits" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def create_accepting_root_org(
    authority: IsolatedDaemon, org_name: str, *, protected: set[str], step: str,
) -> tuple[str, str]:
    supports_exits = _command_supports_exits(authority.command)
    try:
        if supports_exits:
            created = authority.command("org", "create", org_name, "--json", exits=(0, 1))
        else:
            created = authority.command("org", "create", org_name, "--json")
    except ScenarioTimeout:
        raise
    except Exception as error:
        raise_if_daemon_registry_fatal(error, step=step, item="org.create", method="org.create")
        if isinstance(error, (ScenarioFailure, RequestPortError)):
            raise
        raise RegistryOutcomeUnknown(
            "org create outcome unknown after local dispatch error",
            step=step, item="org.create", code="REGISTRY_OUTCOME_UNKNOWN", cause=error,
        ) from None
    if not isinstance(created, Mapping):
        raise RegistryOutcomeUnknown(
            "org create returned non-mapping result",
            step=step, item="org.create", code="REGISTRY_OUTCOME_UNKNOWN",
        )
    if created.get("ok") is not True or created.get("devicePublished") is not True:
        raw_code = created.get("code")
        if isinstance(raw_code, str) and raw_code:
            raise_if_daemon_registry_fatal(
                RequestPortError(raw_code, str(created.get("error") or ""), created.get("data")),
                step=step, item="org.create", method="org.create",
            )
        raise ScenarioFailure("org create failed", step=step, item="org.create", code="ORG_CREATE_FAILED")
    space_id = created.get("spaceId")
    if not isinstance(space_id, str) or not space_id:
        raise ScenarioFailure("org create returned no spaceId", step=step, item="org.create", code="ORG_CREATE_FAILED")
    protected.add(space_id)
    daemon_request(authority, "org.request_policy.set", {"org": f"group-{space_id}", "accept": True}, timeout=30.0)
    addr_resp = daemon_request(authority, "org.address", {"org": f"group-{space_id}"}, timeout=20.0)
    address = addr_resp.get("address")
    if not isinstance(address, str) or not address:
        raise ScenarioFailure("org.address returned no address", step=step, item="org.address", code="ORG_ADDRESS_FAILED")
    protected.add(address)
    return space_id, address


def cleanup_org_on_authority(
    authority: IsolatedDaemon, org_name: str, *, step: str = "teardown",
    best_effort: bool = False, request_fn: Callable[..., dict[str, Any]] | None = None,
) -> None:
    call = request_fn or daemon_request
    if not (authority.root / "state" / "daemon.sock").exists():
        return
    try:
        call(authority, "org.request_policy.set", {"org": org_name, "accept": False}, timeout=15.0)
    except Exception as error:
        raise_if_daemon_registry_fatal(error, step=step, item="org.request_policy.set", method="org.request_policy.set", in_teardown=True)
    try:
        preview = call(authority, "org.delete", {"org": org_name}, timeout=15.0)
    except Exception as error:
        raise_if_daemon_registry_fatal(error, step=step, item="org.delete.preview", method="org.delete", in_teardown=True)
        if not best_effort:
            raise ScenarioFailure(
                "org.delete preview failed on authority", step=step, item="org.delete.preview",
                code=getattr(error, "code", None) or "ORG_DELETE_PREVIEW_FAILED",
            ) from None
        return
    op_id = preview.get("operationId") if isinstance(preview, Mapping) else None
    if not isinstance(preview, Mapping) or preview.get("ok") is False or not isinstance(op_id, str) or not op_id:
        if not best_effort:
            raise ScenarioFailure("org.delete preview returned no operationId", step=step, item="org.delete.preview", code="ORG_DELETE_PREVIEW_FAILED")
        return
    try:
        result = call(authority, "org.delete", {"org": org_name, "confirmed": True, "operationId": op_id}, timeout=30.0)
    except Exception as error:
        raise_if_daemon_registry_fatal(error, step=step, item="org.delete.confirm", method="org.delete", in_teardown=True)
        raise TeardownOutcomeUnknown(
            "confirmed org.delete did not establish its outcome", step=step, item="org.delete.confirm", code="TEARDOWN_OUTCOME_UNKNOWN",
        ) from None
    if not is_confirmed_delete_result(result, expected_operation_id=op_id):
        raise TeardownOutcomeUnknown(
            "confirmed org.delete did not return a confirmed completion result", step=step, item="org.delete.confirm", code="TEARDOWN_OUTCOME_UNKNOWN",
        )


def stop_daemons(daemons: Sequence[IsolatedDaemon]) -> None:
    for daemon in daemons:
        try:
            daemon.stop()
            daemon.wait_stopped()
        except Exception:
            pass
        reap_bootstrap_daemon(daemon)


def assert_post_restart_detached(
    daemon: IsolatedDaemon,
    space_id: str,
    registered_peer_device_id: str,
    registered_peer_keys: Sequence[str],
    *,
    step: str,
    item: str,
) -> dict[str, Any]:
    state = inspect_local_membership_state(
        daemon.root / "home",
        daemon.ps(),
        space_id=space_id,
        registered_peer_device_id=registered_peer_device_id,
        registered_peer_derived_keys=registered_peer_keys,
    )
    for field_name in ("rosterPresent", "memberReady", "registeredPeerAdmitted"):
        if state[field_name] is not False:
            raise ScenarioFailure(
                f"{item} {field_name} remained true after restart",
                step=step,
                item=f"{item}.{field_name}",
                code="POST_RESTART_ADMITTED",
            )
    return state


def wait_authority_revoked_and_leave_deleted(
    authority: IsolatedDaemon,
    space_id: str,
    target_device_id: str,
    target_owner: str,
    *,
    step: str,
    item: str,
    request_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    started = time.monotonic()

    def _probe() -> tuple[str, bool]:
        state = read_authority_member_state(authority.root / "home", space_id, target_device_id)
        leave_present = leave_record_present(authority, space_id, target_owner, request_fn=request_fn)
        return state, leave_present

    state, leave_present = wait_until(
        f"{item} authority sweep",
        _probe,
        lambda pair: pair[0] == "revoked" and pair[1] is False,
        timeout=SWEEP_WINDOW_SECONDS,
        step=step,
        item=item,
        code="AUTHORITY_SWEEP_INCOMPLETE",
    )
    return {
        "memberState": state,
        "leaveRecordPresent": leave_present,
        "elapsedSeconds": elapsed_since(started),
    }
