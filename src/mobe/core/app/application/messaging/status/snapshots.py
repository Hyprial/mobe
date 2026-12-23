"""The per-request worker-status snapshot and local presence projection."""

from __future__ import annotations

from __future__ import annotations
import contextlib
import re
import shlex
import time
from mobe.core.edge.adapters.platform.spec import is_adapter_provider
from collections import defaultdict
from collections.abc import Iterator
from mobe.core.runtime.harness.capabilities import worker_spec
from mobe.core.app.application.model_binding.facts import StartupModels
from mobe.core.app.lifecycle.primitives import session_ref_for
from typing import TYPE_CHECKING
from mobe.core.runtime.agent.desired_state  import (
    DesiredState,
)
from mobe.core.runtime.agent import stored_start_failure
from mobe.kernel import HarnessLaunchSpec, ipc_errors
if TYPE_CHECKING:
    pass



class _WorkerStatusSnapshot:
    """One request's shared view of managed-worker state (ps / agent.list / agent.get).

    The ps storm this replaces: every agent verdict paid one supervisor
    ``status()`` round trip of its own, and ``_canonical_harness_uri``'s
    fallback paid one desired-state load per connector per verdict — N agents
    × M connectors of full loads for a single ps.  Building the two lookup
    tables once per request collapses both to constants, and every row in the
    response then reads the same tables, so one ps is internally consistent
    by construction.  That row consistency is an intentional semantics
    choice, not a side effect of the fix.
    """

    def __init__(
        self,
        *,
        statuses: tuple[dict[str, object], ...],
        running_by_actor: dict[str, bool],
        session_ref_by_actor: dict[str, str | None],
        desired: "DesiredState | None" = None,
        run_states: dict | None = None,
        start_failures: dict | None = None,
    ) -> None:
        self.statuses = statuses
        self.running_by_actor = running_by_actor
        self.session_ref_by_actor = session_ref_by_actor
        # The one desired-state load this request paid (card 259 P1 meets
        # the request snapshot): _actor_status_snapshot reuses it instead of
        # loading a second time.  None when the store had nothing to give.
        self.desired = desired
        self.run_states = run_states or {}
        self.start_failures = start_failures or {}
        self.start_models = StartupModels(desired) if self.start_failures and desired is not None else None


_INTERRUPTED_DOWNLOAD = "上次启动时依赖 claude-agent-sdk "
_REASON_CATEGORY = re.compile("[\u4e00-\u9fff]{2,12}")


def _names_sdk_download(error: str) -> bool:
    return any(f"{step}依赖 claude-agent-sdk " in error for step in ("检查", "下载"))


def _sdk_download_message(error: str) -> str:
    """Say what the last start waited for, without the download's own output.

    Of a final failure the category is kept.  It is Chinese words only, so no
    address, path or credential passes with it.
    """

    if error.startswith(_INTERRUPTED_DOWNLOAD):
        return error
    state, _, reason = error.partition("：")
    failed = "失败" in state
    step = "检查" if "正在检查" in state else "下载"
    if "再次启动" in state:
        return (
            "下载依赖 claude-agent-sdk 失败，请稍后再次启动"
            if failed
            else f"正在{step}依赖 claude-agent-sdk，{step}在后台继续，完成后请再次启动"
        )
    if not failed:
        return f"正在{step}依赖 claude-agent-sdk，完成后自动启动；进度见 mobe agent top"
    if "手动启动" in state and _REASON_CATEGORY.fullmatch(reason):
        return f"下载依赖 claude-agent-sdk 失败，请手动启动：{reason}"
    outcome = "不会再自动重试，请手动启动" if "手动启动" in state else "会自动重试"
    return f"下载依赖 claude-agent-sdk 失败，{outcome}；原因见 mobe agent top"


def _download_start_failure(
    snapshot: _WorkerStatusSnapshot, agent: object
) -> tuple[str, str, int] | None:
    """Operation id, text and time for an Agent stored as ``failed`` for its download (#2237).

    It is stored before the download begins, so while its harness still waits
    the text is the one of the running download.  The id changes with every
    new failure, as that of a lifecycle operation does.
    """

    if snapshot.desired is None:
        return None
    rows = {row.get("id"): row for row in snapshot.statuses if isinstance(row, dict)}
    for spec in snapshot.desired.harnesses:
        if spec.name != agent.actor:
            continue
        failure = stored_start_failure(snapshot.desired, spec)
        if failure is None:
            continue
        harness_id = f"{spec.harness}:{spec.member or spec.name}"
        message, at_ms = failure
        row = rows.get(harness_id, {})
        if row.get("running"):
            return None
        note = download_note(spec, message, row.get("state"), row.get("error"))
        return f"restore:{harness_id}:{at_ms}", note, at_ms
    return None


def download_note(spec: HarnessLaunchSpec, message: str, state: object, error: object) -> str:
    """What a user reads about ``spec``, stored as failed for its download with ``message`` (#2237).

    ``state`` and ``error`` are those of its harness.  They are newer than the
    stored message, which a final failure replaces a moment later.
    """

    if isinstance(error, str) and _names_sdk_download(error):
        if state != "failed":
            return _sdk_download_message(error)
        if "失败" in error.partition("：")[0]:
            message = error
    if spec.member not in (None, spec.name):
        return _stopped_member_note(spec, message)
    return _sdk_download_message(message)


def _stopped_member_note(spec: HarnessLaunchSpec, message: str) -> str:
    """Why a declared member stays stopped, and the command that starts it (#2237).

    Nothing starts such a member again by itself, nor does a start of its Agent.
    """

    command = ["mobe", "agent", "start", spec.harness, "--name", spec.name, "--member", str(spec.member)]
    if spec.headless:
        command.append("--headless")
    state, _, reason = message.partition("：")
    if state.startswith(_INTERRUPTED_DOWNLOAD):
        cause, first = "上次启动时依赖 claude-agent-sdk 没有下载完", "请"
    else:
        known = f"（{reason}）" if _REASON_CATEGORY.fullmatch(reason) else ""
        cause, first = f"下载依赖 claude-agent-sdk 失败{known}", "请处理后"
    return f"成员 {spec.member} 已停止：{cause}。{first}运行 `{shlex.join(command)}`"


class _WorkerSnapshotMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    @contextlib.contextmanager
    def _worker_status_snapshot(self) -> Iterator[_WorkerStatusSnapshot]:
        """Install one shared worker-status snapshot for the calling request.

        The liveness ``worker_running`` callback is injected once at
        construction time, so a per-request snapshot cannot be threaded
        through it as an argument — it is swapped behind this handle instead.
        The handle is a thread-local because IPC clients each serve on their
        own thread: one request's tables never leak into a concurrent
        request's verdicts.
        """

        snapshot = self._build_worker_status_snapshot()
        previous = self._current_worker_snapshot()
        self._worker_snapshot_local.current = snapshot
        try:
            yield snapshot
        finally:
            self._worker_snapshot_local.current = previous

    def _cell_run_state_rows(self, *, completed_stops=None):
        domains = getattr(self, "_agent_session_domains", None)
        if domains is None:
            return {}
        actor_registry = getattr(self, "_cell_actor_registry", None)
        return domains.cells.run_states({}, {},
                                        now_ms=time.time_ns() // 1_000_000,
                                        monotonic_ms=time.monotonic_ns() // 1_000_000,
                                        cell_actors=actor_registry, completed_stops=completed_stops)

    def _cell_run_state_field(self, actor):
        snapshot = self._current_worker_snapshot()
        rows = snapshot.run_states if snapshot is not None else self._cell_run_state_rows()
        return {"runState": rows[actor]} if actor in rows else {}

    def _startup_failure_field(self, agent):
        snapshot = self._current_worker_snapshot()
        if snapshot is None:
            return {}
        download = _download_start_failure(snapshot, agent)
        if download is not None:
            operation_id, message, failed_at = download
            return {"startupFailure": {"operationId": operation_id,
                    "code": ipc_errors.HARNESS_START_FAILED, "message": message, "failedAtMs": failed_at}}
        row = getattr(snapshot, "start_failures", {}).get(agent.uri)
        if row is None:
            return {}
        operation, error, failed_at = row
        target = operation.target
        if (operation.observed_entity_token != agent.entity_token
                or target.harness.cwd != agent.cwd
                or target.harness.harness != (agent.preferred_harness or agent.last_harness)
                or snapshot.start_models is None
                or not snapshot.start_models.matches(self, agent, target.harness)):
            return {}
        if target.harness.model_binding is None and (
                target.harness.model != agent.model
                or target.harness.model_provider != agent.provider
        ):
            return {}
        message = "Harness did not become ready; check its configuration."
        if "configured Pi model is unavailable" in error:
            message = "configured Pi model is unavailable; check the selected model configuration"
        elif _names_sdk_download(error):
            message = _sdk_download_message(error)
        return {"startupFailure": {"operationId": operation.operation_id,
                "code": ipc_errors.HARNESS_START_FAILED, "message": message, "failedAtMs": failed_at}}

    def _build_worker_status_snapshot(self) -> _WorkerStatusSnapshot:
        """One supervisor round trip + one desired-state load, as two tables.

        Kind lookup uses the same unambiguous worker resolver as individual
        reads. ``running_by_actor`` scans statuses in order and claims both
        the canonical URI and the bare name;
        ``session_ref_by_actor`` scans harness specs in order and records each
        member's ref, so a later same-name member is not hidden by setdefault.
        """

        report = getattr(self._harnesses, "status", None)
        statuses = report() if callable(report) else ()
        if not isinstance(statuses, tuple | list):
            statuses = ()
        try:
            desired_loaded = self.desired_state.load()
            specs = desired_loaded.harnesses
        except Exception:  # noqa: BLE001 - mirrors _canonical_harness_uri
            desired_loaded = None
            specs = ()
        # Group once to keep snapshot construction linear in fleet size.
        # Adapter metadata must not supply an agent's pinned owner.
        grouped: dict[str, list[HarnessLaunchSpec]] = defaultdict(list)
        for spec in specs:
            grouped[spec.name].append(spec)
        specs_by_name = {
            name: worker_spec(candidates, name) for name, candidates in grouped.items()
        }
        specs_by_status_id = {
            f"{spec.harness}:{spec.member or spec.name}": spec for spec in specs
        }
        running_by_actor: dict[str, bool] = {}
        for status in statuses:
            if not isinstance(status, dict):
                continue
            name = status.get("name")
            if not isinstance(name, str) or not name:
                continue
            if status.get("adapter") is not None or is_adapter_provider(status.get("runtime")):
                continue
            running = bool(status.get("running"))
            status_spec = specs_by_status_id.get(str(status.get("id")))
            running_by_actor.setdefault(
                self._canonical_harness_uri(
                    name, status_spec or specs_by_name.get(name)
                ),
                running,
            )
            running_by_actor.setdefault(name, running)
        read_refs = getattr(self._harnesses, "projected_worker_session_refs", None)
        refs = read_refs() if callable(read_refs) else {}
        session_ref_by_actor: dict[str, str | None] = {}
        for spec in specs:
            session_ref_by_actor[
                self._canonical_harness_uri(spec.name, spec)
            ] = session_ref_for(
                refs,
                harness=spec.harness,
                name=spec.name,
                member=spec.member,
            )
        journal = getattr(self, "_lifecycle_manager", None)
        failures, stops = journal.read_runtime_receipts() if journal is not None else ({}, {})
        return _WorkerStatusSnapshot(
            start_failures=failures,
            statuses=tuple(statuses),
            running_by_actor=running_by_actor,
            session_ref_by_actor=session_ref_by_actor,
            desired=desired_loaded,
            run_states=_WorkerSnapshotMixin._cell_run_state_rows(self, completed_stops=stops),
        )
