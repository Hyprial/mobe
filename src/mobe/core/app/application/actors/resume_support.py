"""Session checks before and after a resumed start."""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from mobe.identity import AgentError, AgentHomeError as RegistryHomeError
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors
from mobe.core.app.lifecycle.primitives import (
    StrictResumeError,
    require_resumable_harness,
    require_resumable_session,
    strict_resume,
)
from mobe.core.app.lifecycle_manager import LifecycleOperation, LifecycleSpec


class _ResumeSupportMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    def _require_resumable_session(
        self,
        spec: HarnessLaunchSpec,
        session_ref: str,
        *,
        runtime_context: Any = None,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        """Refuse a resume whose transcript the harness would not find.

        Checked BEFORE anything starts, in the same HOME the daemon hands its
        children: pi given an unknown ``--session-id`` warns and begins a
        fresh session under that very id, so the post-start id comparison in
        :meth:`_verify_started_resume` passes on a cold start.  For pi this
        file check is the gate that holds.  The session of an agy terminal
        member is mobe's own name and has no transcript, so only the session
        that this member already holds passes.
        """

        if spec.harness == "agy" and not spec.headless and any(
            (row.harness, row.name, row.member or row.name, row.session_ref)
            == ("agy", spec.name, spec.member or spec.name, session_ref)
            for row in self.desired_state.load().harnesses
        ):
            return
        if spec.model_binding is not None:
            from mobe.core.app.application.model_binding.admission import refuse_resume, saved_session_model, select
            from mobe.core.runtime.ports.interface import binding_directory
            select(self, spec)
            rows = self.desired_state.load().harnesses
            if saved_session_model(rows, spec) != spec.model:
                refuse_resume(rows, spec)
            root = binding_directory(spec, self._agent_registry.home_receipt(spec.name).path)
            try:
                root_stat = os.lstat(root)
            except FileNotFoundError as error:
                raise DaemonRequestError(
                    ipc_errors.RESUME_SESSION_NOT_FOUND,
                    f"cannot resume {spec.harness} session {session_ref!r} for {spec.name}: "
                    "private model session is missing; nothing was started",
                    {"reason": "not-found"},
                ) from error
            except OSError as error:
                raise DaemonRequestError(
                    ipc_errors.RESUME_SESSION_NOT_FOUND,
                    f"Private model session cannot be inspected: {error}",
                    {"reason": "unusable"},
                ) from error
            if not stat.S_ISDIR(root_stat.st_mode):
                raise DaemonRequestError(
                    ipc_errors.RESUME_SESSION_NOT_FOUND,
                    "Private model session path is not a directory.",
                    {"reason": "unusable"},
                )
            if spec.harness in {"claude", "codex", "pi"}:
                require_resumable_session(
                    harness=spec.harness, name=spec.name,
                    cwd=spec.cwd or "", session_ref=session_ref, home=root,
                    config_home=root / "claude" if spec.harness == "claude" else root,
                    pi_sessions=root / "sessions",
                )
            return
        require_resumable_harness(spec.harness)
        if spec.cwd is not None:
            cwd = spec.cwd
        else:
            try:
                cwd = self._agent_session_domains.agent.prepare_workspace(spec.name)
            except RegistryHomeError as error:
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    f"cannot resolve default workspace for {spec.name}: {error}",
                ) from error
        if runtime_context is None:
            agent = self.agents.get(spec.name)
            if agent is not None and agent.config is not None:
                from mobe.core.runtime.ports import AgentConfigError
                from mobe.identity import AgentHomeError
                from mobe.core.runtime.ports import AgentRuntimeError

                try:
                    runtime_context = self._agent_session_domains.agent.prepare_runtime_context(
                        agent.actor,
                        spec.harness,
                        cwd,
                        None,
                        legacy_reporter=self._report_legacy_agent_home,
                    )
                except (
                    AgentError,
                    AgentConfigError,
                    AgentHomeError,
                    AgentRuntimeError,
                ) as error:
                    raise DaemonRequestError(
                        ipc_errors.INVALID_ARGUMENT,
                        f"cannot resolve agent-home P2 session root for "
                        f"{spec.harness}:{spec.name}: {error}",
                    ) from error
                if runtime_context is None:
                    raise DaemonRequestError(
                        ipc_errors.INVALID_ARGUMENT,
                        f"agent-home P2 session root is unavailable for "
                        f"{spec.harness}:{spec.name}",
                    )
                self._report_agent_runtime_notices(runtime_context)
        home = Path(environment.get("HOME") or Path.home()) if environment else Path.home()
        config_home = None
        if spec.harness == "claude" and environment is not None:
            config_home = Path(environment.get("CLAUDE_CONFIG_DIR") or home / ".claude")
        elif spec.harness == "codex" and runtime_context is None and environment is not None:
            codex_home = environment.get("CODEX_HOME")
            if codex_home:
                config_home = Path(codex_home)
        pi_agent_dir = (
            environment.get("PI_CODING_AGENT_DIR")
            if environment is not None and "PI_CODING_AGENT_DIR" in environment
            else os.environ.get("PI_CODING_AGENT_DIR")
        )
        require_resumable_session(
            harness=spec.harness,
            name=spec.name,
            cwd=cwd,
            session_ref=session_ref,
            home=home,
            pi_agent_dir=pi_agent_dir,
            runtime_context=runtime_context,
            config_home=config_home,
            pi_sessions=None if runtime_context is None else runtime_context.roots.session_root,
        )

    def _check_launch_resumable_session(
        self,
        spec: HarnessLaunchSpec,
        session_ref: str,
        *,
        runtime_context: Any = None,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        """Run the on-disk resume check for connector launch without re-entering preflight stubs."""

        _ResumeSupportMixin._require_resumable_session(
            self,
            spec,
            session_ref,
            runtime_context=runtime_context,
            environment=environment,
        )

    def _has_saved_session(
        self,
        spec: HarnessLaunchSpec,
        session_ref: str,
        *,
        runtime_context: Any = None,
        environment: Mapping[str, str] | None = None,
    ) -> bool:
        """Whether a session the user did not name can be continued as far as is known before the start.

        Without one the connector decides (#2542): a missing conversation gives way to
        a new one, and one that cannot be read refuses the start.

        Preflight callers omit ``runtime_context`` and ``environment`` and go through the
        instance's two-argument ``_require_resumable_session`` seam. Connector launch checks
        pass launch context/environment and run :meth:`_check_launch_resumable_session`
        directly on disk without triggering preflight monkeypatches a third time.
        """

        try:
            if runtime_context is None and environment is None:
                self._require_resumable_session(spec, session_ref)
            else:
                self._check_launch_resumable_session(
                    spec,
                    session_ref,
                    runtime_context=runtime_context,
                    environment=environment,
                )
        except DaemonRequestError as error:
            if (
                error.code == ipc_errors.RESUME_SESSION_NOT_FOUND
                and (error.data or {}).get("reason") == "not-found"
            ):
                return False
            raise
        return True

    def _verify_started_resume(
        self, spec: HarnessLaunchSpec, session_ref: str, *, timeout: float,
        stopped_undo: LifecycleOperation | None = None,
    ) -> str:
        """The started worker must be ON the requested session, or not run.

        The strict resume check shared by start-with-resume operations.  On failure the worker
        is deactivated: an error with a fresh-session worker still running
        behind it under the same name is the one outcome worse than either.
        """

        assert self._harnesses is not None
        try:
            return strict_resume(
                self._harnesses,
                harness=spec.harness,
                name=spec.name,
                member=spec.member,
                session_ref=session_ref,
                timeout=timeout,
            )
        except StrictResumeError as error:
            failure = error
        undo_id = f"lifecycle-start-resume-undo:{uuid4().hex}"
        if stopped_undo is None:
            self._run_lifecycle_operation(LifecycleOperation.deactivate(undo_id, self._lifecycle_spec(spec)))
            detail = (
                f"did not become ready within {timeout}s"
                if not failure.ready
                else f"established session {failure.data['established']!r} instead"
            )
            raise DaemonRequestError(
                ipc_errors.STRICT_RESUME_FAILED,
                f"resume of {spec.harness} session {session_ref!r} for {spec.name} "
                f"did not hold: the worker {detail}; it was stopped rather than "
                "left running on a fresh session",
                failure.data,
            ) from failure
        try:
            target = self._stopped_resume_cleanup_target(stopped_undo)
            self._run_lifecycle_operation(LifecycleOperation.deactivate(undo_id, target))
        except (DaemonRequestError, RuntimeError) as error:
            self._log_lifecycle_operation(
                "warn", "daemon.lifecycle.resume_cleanup.failed",
                operationId=undo_id, errorCode=getattr(error, "code", None),
            )
        raise failure

    def _stopped_resume_cleanup_target(self, operation: LifecycleOperation) -> LifecycleSpec:
        journal = self._state_persistence.settled_journal
        start_id = operation.operation_id
        owned = set(journal.compensable_forward(start_id))
        harness_receipt = journal.completed_receipt(start_id, "harness.ensure", "forward")
        fences = (("harness", harness_receipt.resource_token),) + tuple(
            (domain, journal.forward_resource_token(start_id, ensure))
            for domain, ensure in (
                ("route", "route.managed.ensure"),
                ("agent", "agent.bind"),
            )
            if ensure in owned
        )
        return replace(operation.target, deactivate_fences=fences,
                       expected_launch_attempt=harness_receipt.attempt_token)
