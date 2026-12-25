"""The agent.start IPC orchestration, split out of ``lifecycle_ops``.

Decision record (implB3, 2026-11-02; revB2 REJECT @ dd52727e49)
- B2-2: ``start_agent`` routes every start — fresh and existing — through
  the registered ``agent.create`` authority with ``existing="reuse"`` before
  the lifecycle attempt, restoring the CLI's create-before-start ordering
  (``_create_agent_for_start``): the harness-bound create refuses a served
  agent before its ``_ensure_agent`` mutation, so the running refusal still
  precedes any mutation, and a failed start still leaves the requested
  provider/model and runtime-capability updates applied.  The cwd/command
  composition moved ahead of the create so the record update and the launch
  carry the same cwd; the adapter, user-proxy and binary-pin preflights stay
  ahead of the create so a refused start leaves no trace.
- B2-3: direct agent-domain calls in this method (``native_actor``,
  ``agents.get/require``, workspace resolution) no longer need their own
  translation: the ``agent.start`` registry binding applies the single legacy
  ``agent.*`` translation (``call_with_legacy_agent_errors``) around the
  whole orchestration.

Decision record (I2, UUID addressing merge into 0.5.5.4)
- A registered agent is resolved through the registry (``agents.get``), so
  every spelling the registry answers — its name, live display name, ``a.``
  id or id URI — reaches the same record, and the record's actor key drives
  the desired-state match, ``agent.create`` and the launch.  Only a name with
  no record goes through ``native_actor``, the single creation gate.
- The module is a one-file subpackage because ``actors/`` is at its direct
  file limit; ``_LifecycleOpsMixin`` inherits this mixin, as
  ``_AgentsRegistryMixin`` inherits ``_AgentAddressAdmissionMixin``.

2026-11-14: explicit cwd overrides prior intent and uses the harness cwd
validator before record mutation. Agent home, identity and credentials stay
put. Once agent.create accepts it, a later launch failure retains the setting.

Pi approve is an explicit directory-bound launch approval, retained with cwd
in desired state for automatic restoration, not a one-shot permission. False
refuses before mutation even with stored --approve; omission approves the folder
of an interactive member (#2464), but not a saved folder that now leads elsewhere,
and changes nothing for a headless one. The existing argument merge and Pi project guard remain authoritative.

2026-12-03 A8: a harness-related start failure reaches the caller as a
neutral code plus ``data.harness``, and ``agent.start`` is the only method
that declares these codes.  The lifecycle result carries a bare code, so
this orchestration is the one place that knows both the code and the
requested harness; both exits (the explicit Pi approval refusal and a
refusal from ``_ipc_lifecycle_start``) go through ``_with_harness``.
The internal ``_ipc_lifecycle_start`` funnel itself attaches nothing: it is
shared with the routine coordinator and member handover and declares neither
code.

2026-12-03 S4 (hc-intg): the create and lifecycle authorities run under one
request through ``orchestrator.start_member``.  The A8 wrapper for the
lifecycle refusal therefore sits at that funnel's exit, before its rollback,
in ``_start_claimed_member``.  The explicit Pi approval refusal stays
wrapped here.

2026-12-25 (#2464): an ended member starts with the model of its own row when
the request and the Agent's saved model configuration name none, as it already
did with its folder, command and arguments.  The harness alone decides how a
member runs: Jev is a worker inside the daemon, every other one gets a terminal.
The check before the start sees that model and provider too when the member has a
name of its own: what the Agent holds is not its choice.  The Agent's own member
is judged by the Agent.
"""

from __future__ import annotations
from functools import partial

from dataclasses import replace
import os
import sys
import time
from pathlib import Path
from typing import Any

from mobe.core.edge.adapters.platform.spec import is_adapter_provider
from mobe.core.runtime.harness.actor.io_port import (
    HarnessCwdMissingError,
    validate_harness_cwd,
)
from mobe.core.edge.api.ipc.params import (
    JsonObject,
    _optional_string_param,
    _required_string,
)
from .preflight import check_member
from mobe.core.app.lifecycle.program_check import EXPECTED_ROW, program_to_run, require_program
from mobe.core.app.terminals.members import member_may_run

from .orchestrator import member_start_gate, start_member
from mobe.kernel import DECLARED_HARNESSES, WORKER_HARNESS, DaemonRequestError, HarnessLaunchSpec, ipc_errors
from mobe.kernel import LIFECYCLE_WAIT_MARGIN_SECONDS


_HARNESS_FAILURE_CODES = frozenset({
    ipc_errors.HARNESS_CREDENTIAL_MISSING, ipc_errors.HARNESS_LAUNCH_UNTRUSTED,
})


def _with_harness(error: DaemonRequestError, harness: str) -> DaemonRequestError:
    """Add the requested harness to neutral start failures when absent."""
    data = error.data if isinstance(error.data, dict) else {}
    if error.code not in _HARNESS_FAILURE_CODES or "harness" in data:
        return error
    return DaemonRequestError(error.code, str(error), {**data, "harness": harness})


class _AgentStartMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    def agent_tui_attach(self, params):
        from mobe.core.app.terminals.members import query_attach

        return query_attach(self, params)

    def _start_operator_tty_attach(self, params, terminal_ref, tty_fd, peer_pid):
        from mobe.core.app.terminals.members import start_viewer

        return start_viewer(self, params, terminal_ref, tty_fd, peer_pid)

    def start_agent(self, params) -> Any:
        confirm_deadline = time.monotonic() + LIFECYCLE_WAIT_MARGIN_SECONDS
        plain_name = _required_string(params.get("name"), "name")
        agent = self.agents.get(plain_name)
        name = agent.actor if agent is not None else self.agents.native_actor(plain_name)
        requested_member = _optional_string_param(params.get("member"), "member")
        with member_start_gate(self, requested_member or name):
            return self._start_agent_member(
                params, name, requested_member, confirm_deadline=confirm_deadline
            )

    def _bring_back(self, params, name, harness, member) -> JsonObject | None:
        """Answer for a member the restore after a daemon restart gave up on; None leaves it to the launch."""
        from mobe.core.app.terminals.members import restore_by_hand, start_failed, started_member_refs
        from ..lifecycle_ops import START_FAILURE_OBSERVATION_SECONDS

        brought = restore_by_hand(self, name, harness, member, params.get("sessionRef"))
        if brought is None:
            return None
        row, begun = brought
        failed = start_failed(self, begun, START_FAILURE_OBSERVATION_SECONDS)
        ready = self._observe_start_readiness(row.harness, name, member=row.member)
        if failed and not ready:
            raise DaemonRequestError(ipc_errors.HARNESS_START_FAILED, "The Agent was started and ended at once.")
        options = sorted(set(params) - {"name", "harness", "member", "sessionRef"})
        warnings = [f"Started again with its saved options; not used: {', '.join(options)}. "
                    "Stop the Agent and start it to use them."] if options else []
        return {"ok": True, "accepted": True, "running": ready,
                **({"warnings": warnings} if warnings else {}), **started_member_refs(self, row)}

    def _start_agent_member(self, params, name, requested_member, *, confirm_deadline=None):
        agent = self.agents.get(name)
        requested_harness = _optional_string_param(params.get("harness"), "harness")
        requested_provider = _optional_string_param(params.get("provider"), "provider")
        requested_model = _optional_string_param(params.get("model"), "model")
        requested_cwd = _optional_string_param(params.get("cwd"), "cwd")
        session_ref = _optional_string_param(params.get("sessionRef"), "sessionRef")
        if session_ref is not None and agent is None:
            raise DaemonRequestError(ipc_errors.AGENT_NOT_FOUND, "Resume requires an existing Agent.")
        restored = self._bring_back(params, name, requested_harness, requested_member or name)
        if restored is not None:
            return restored
        members = [item for item in self.desired_state.load().harnesses
                   if item.name == name and (item.member or name) == (requested_member or name)]
        retained = next((item for item in members if item.status == "stopped" and requested_harness in (None, item.harness)), None)
        from mobe.core.app.application.model_binding.admission import pin, status

        binding = (None if agent is None else status(
            self, agent, requested_member if requested_member not in (None, name) else agent.uri,
        ).binding)
        harness = requested_harness or (
            retained.harness if retained is not None else
            binding.configuration.harness if binding is not None else
            agent.preferred_harness if agent is not None else None
        )
        if harness is None:
            intents = [item.harness for item in members]
            if len(intents) == 1:
                harness = intents[0]
        if harness is None:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                "agent.start needs a harness: pass harness, or register a "
                "preferred harness by creating the agent first",
            )
        if harness == "jev":
            from mobe.core.domain.cells.interface import refuse_external_launch, refuse_foreign_owner_launch

            refuse_external_launch(agent)
            refuse_foreign_owner_launch(agent, self.owner)
            if binding is None:
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT,
                                         "Configure a Jev binding with agent.model.configure before starting.")
            if any(key in params for key in ("provider", "model", "sessionRef")):
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Start Jev with its saved model binding only.")
        headless = harness == WORKER_HARNESS
        selected = pin(self, HarnessLaunchSpec(harness, name, member=requested_member,
                       model=requested_model, model_provider=requested_provider))
        if "approve" in params:
            if harness != "pi" or not isinstance(params["approve"], bool):
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT, "approve is a Pi-only boolean"
                )
            if params["approve"] is False:
                raise _with_harness(
                    DaemonRequestError(
                        ipc_errors.HARNESS_LAUNCH_UNTRUSTED,
                        "Pi working directory was not approved",
                    ),
                    harness,
                )
            if requested_cwd is None or not requested_cwd.strip():
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT, "Pi approval requires explicit cwd"
                )
        if is_adapter_provider(harness):
            raise DaemonRequestError(
                ipc_errors.USE_ADAPTER_COMMAND,
                f"{harness} is an external-platform adapter; use "
                "'mobe adapter start <name>'",
            )
        if harness not in DECLARED_HARNESSES:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                f"unknown harness {harness!r}; expected one of "
                f"{', '.join(sorted(DECLARED_HARNESSES))}",
            )
        stored_args = () if agent is None or params.get("ignoreStoredHarnessArgs") is True else agent.args_for(harness)
        kept = {} if (retained is None or retained.model_binding is not None or requested_model is not None
                      or requested_provider is not None) else {
            key: value for key, value in (("model", retained.model), ("model_provider", retained.model_provider))
            if value is not None}
        own_choice = kept if selected.model_binding is None and requested_member not in (None, name) else {}
        check_member(
            self, agent, replace(selected, **own_choice, args=(*stored_args, *params.get("args", ()))), members,
            logical=binding is not None,
            confirm_deadline=confirm_deadline,
        )
        prior = next((item for item in members if item.harness == harness), None)
        pinned_binary: str | None = None
        stored = prior.command if prior is not None else None
        require_program(harness, stored, partial(member_may_run, self, selected), selected)
        if harness in {"claude", "pi", "codex", "agy"} and not (stored and EXPECTED_ROW.get(None) is not None):
            pinned_binary = program_to_run(harness, stored)
        if prior is not None:
            cwd = prior.cwd
            command = list(prior.command) if prior.command else None
        else:
            cwd = agent.cwd if agent is not None and agent.cwd else None
            if harness == "jev":
                command = [
                    os.path.abspath(sys.executable),
                    "-m",
                    "mobe.core.edge.adapters.harness.python_worker._python_worker",
                    "--kind",
                    "jev",
                ]
            else:
                command = None
        if pinned_binary is not None and pinned_binary != (command or [None])[0]:
            command = [pinned_binary, *(command or [])[1:]]
        if requested_cwd is not None:
            if not Path(requested_cwd).is_absolute():
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT, "cwd must be an absolute directory path"
                )
            try:
                validate_harness_cwd(
                    HarnessLaunchSpec(harness, name, cwd=requested_cwd)
                )
            except HarnessCwdMissingError as error:
                raise DaemonRequestError(error.code, str(error)) from error
            cwd = requested_cwd
        if cwd is None:
            cwd = self._agent_session_domains.agent.resolve_workspace_path(name)
        exclude_stored_pi_approval = False
        if harness == "pi" and (retained is not None or params.get("approve") is True
                                or not headless and requested_cwd is not None):
            try:
                canonical_cwd = Path(cwd).resolve(strict=True)
            except (OSError, RuntimeError) as error:
                if requested_cwd is not None:
                    raise DaemonRequestError(
                        HarnessCwdMissingError.code, "Working directory is unavailable"
                    ) from error
                exclude_stored_pi_approval = True
            else:
                cwd = str(canonical_cwd)
                exclude_stored_pi_approval = retained is not None and cwd != retained.cwd
        create_params: JsonObject = {
            "name": name,
            "existing": "reuse",
            "harness": harness,
            "cwd": str(cwd),
            "member": requested_member or name,
        }
        if binding is None and requested_provider is not None:
            create_params["provider"] = requested_provider
        if binding is None and requested_model is not None:
            create_params["model"] = requested_model
        inherited = retained.args if retained is not None else ()
        args = list(params.get("args", inherited))
        if exclude_stored_pi_approval and ("args" not in params or requested_cwd is None):
            args = [arg for arg in args if arg != "--approve"]
        chosen = harness == "pi" and not headless and not (exclude_stored_pi_approval and requested_cwd is None)
        if (params.get("approve") is True or chosen) and "--approve" not in args:
            args.append("--approve")
        if session_ref is None and retained is not None:
            session_ref = retained.session_ref
        if selected.model_binding is not None and session_ref is not None:
            from mobe.core.app.application.model_binding.admission import saved_session_model, refuse
            saved = saved_session_model(members, replace(selected, session_ref=session_ref))
            if saved != selected.model:
                refuse(ipc_errors.MODEL_RESUME_MISMATCH, 'admission', 'model-mismatch')
        launch: JsonObject = {
            "provider": harness,
            "name": name,
            "headless": headless,
            "args": args,
            "cwd": str(cwd),
            "ignoreStoredHarnessArgs": (
                params.get("ignoreStoredHarnessArgs") is True
            ),
        }
        if command:
            launch["command"] = command
        if requested_provider is not None:
            launch["modelProvider"] = requested_provider
        if requested_model is not None:
            launch["model"] = requested_model
        else:
            launch.update({"modelProvider" if key == "model_provider" else key: value for key, value in kept.items()})
        if selected.model_binding is not None:
            launch.update(modelBinding=dict(selected.model_binding), model=selected.model,
                          modelProvider=selected.model_provider)
        if requested_member is not None:
            launch["member"] = requested_member
        for key in ("effort", "nickname"):
            if key in params:
                launch[key] = params[key]
        if session_ref is not None:
            launch["sessionRef"] = session_ref
        return start_member(self, agent, launch, create_params,
                            replace(selected, cwd=str(cwd), args=tuple(args), session_ref=session_ref),
                            retained=retained, exclude_stored_pi_approval=exclude_stored_pi_approval)


__all__ = ["_AgentStartMixin"]
