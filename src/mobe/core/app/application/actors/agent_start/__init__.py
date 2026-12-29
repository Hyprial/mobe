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
refuses before mutation even with stored --approve; omission never approves a folder
(#2827): a remembered approval counts for its own folder only, not when that folder
changed or now leads elsewhere, and any other folder starts without approval.
The existing argument merge and Pi project guard remain authoritative.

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
did with its folder, command and arguments.  A Pi folder that was not approved
(``--no-approve``) stays so at every later start, by the user, at a restore and when
a message arrives (*still*, no request field), until the user approves it.
The harness alone decides how a member runs: Jev is a worker inside the daemon, every other one gets a terminal.

2026-12-25 (#2994): a member whose model comes from Magpie is refused before
the record changes when the user has to fix Magpie first.
``preflight.check_models`` asks last, after every refusal that needs no launch.
"""

from __future__ import annotations

from dataclasses import replace
import os
import shutil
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
from ..harness_args import PI_APPROVAL, pi_folder_now
from .preflight import check_member, check_member_not_running
from .orchestrator import member_start_gate, old_codex_warning, start_member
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

    def start_agent(self, params, *, still=None) -> Any:
        """Start a member; with *still* only the Agent that is already there, and None if *still* says no.

        *still* is asked once the gate of the member is held and again directly before the launch.  Only a start for a
        message has it, so nobody may be there to answer: it approves nothing and opens no conversation that is in use.
        """
        confirm_deadline = time.monotonic() + LIFECYCLE_WAIT_MARGIN_SECONDS
        plain_name = _required_string(params.get("name"), "name")
        agent = self.agents.get(plain_name)
        name = agent.actor if agent is not None else self.agents.native_actor(plain_name)
        requested_member = _optional_string_param(params.get("member"), "member")
        with member_start_gate(self, requested_member or name):
            if still is not None and not still():
                return None
            return self._start_agent_member(
                params, name, requested_member, confirm_deadline=confirm_deadline, still=still
            )

    def _bring_back(self, params, name, harness, member) -> JsonObject | None:
        """Answer for a member the restore after a daemon restart gave up on; None leaves it to the launch."""
        from mobe.core.app.terminals.members import restore_by_hand, start_failed, started_member_refs
        from ..lifecycle_ops import START_FAILURE_OBSERVATION_SECONDS

        brought = restore_by_hand(self, name, harness, member, params.get("sessionRef"))
        if brought is None:
            return None
        row, begun = brought
        ready = False
        if begun is None or begun.starting:
            start_failed(self, begun, START_FAILURE_OBSERVATION_SECONDS)
            ready = self._observe_start_readiness(row.harness, name, member=row.member)
        old_codex = old_codex_warning(row, row.command)
        if start_failed(self, begun, 0) and not ready:
            raise DaemonRequestError(
                ipc_errors.HARNESS_START_FAILED,
                " ".join(["The Agent was started and ended at once.", *old_codex]),
            )
        options = sorted(set(params) - {"name", "harness", "member", "sessionRef"})
        warnings = self._startup_warnings(row)
        if begun is not None and begun.failed is None and not ready:
            warnings.insert(0, "The Agent is still being started; it does not run yet. "
                               "Check it with `mobe agent list`.")
        if options:
            warnings.append(f"Started again with its saved options; not used: {', '.join(options)}. "
                            "Stop the Agent and start it to use them.")
        warnings.extend(old_codex)
        return {"ok": True, "accepted": True, "running": ready,
                **({"warnings": warnings} if warnings else {}), **started_member_refs(self, row)}

    def _start_agent_member(self, params, name, requested_member, *, confirm_deadline=None, still=None):
        agent = self.agents.get(name)
        requested_harness = _optional_string_param(params.get("harness"), "harness")
        requested_vendor = _optional_string_param(params.get("provider"), "provider")
        requested_model = _optional_string_param(params.get("model"), "model")
        requested_cwd = _optional_string_param(params.get("cwd"), "cwd")
        session_ref = _optional_string_param(params.get("sessionRef"), "sessionRef")
        if session_ref is not None and agent is None:
            raise DaemonRequestError(ipc_errors.AGENT_NOT_FOUND, "Resume requires an existing Agent.")
        if params.get("approve", True) is True:
            restored = self._bring_back(params, name, requested_harness, requested_member or name)
            if restored is not None:
                return restored
        members = [item for item in self.desired_state.load().harnesses
                   if item.name == name and (item.member or name) == (requested_member or name)]
        retained = next((item for item in members if item.status == "stopped" and requested_harness in (None, item.harness)), None)
        from mobe.core.app.application.model_binding.admission import prepare_start, status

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
            from mobe.core.domain.cells.interface import refuse_foreign_owner_launch

            refuse_foreign_owner_launch(agent, self.owner)
            if binding is None:
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT,
                                         "Configure a Jev binding with agent.model.configure before starting.")
            if any(key in params for key in ("provider", "model", "sessionRef")):
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Start Jev with its saved model binding only.")
        headless = harness == WORKER_HARNESS
        requested = HarnessLaunchSpec(
            harness, name, member=requested_member, model=requested_model
        ).with_model_vendor(requested_vendor)
        check_member_not_running(
            self, agent, requested, members, confirm_deadline=confirm_deadline
        )
        selected = prepare_start(self, requested)
        agent = self.agents.get(name)
        if binding is None and agent is not None:
            binding = status(
                self, agent, requested_member if requested_member not in (None, name) else agent.uri,
            ).binding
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
        check_member(
            self, agent, selected, members, logical=binding is not None,
            confirm_deadline=confirm_deadline, running_checked=True,
        )
        prior = next((item for item in members if item.harness == harness), None)
        pinned_binary: str | None = None
        if harness in {"claude", "pi", "codex", "agy"} and (
            prior is None or not prior.command or not Path(prior.command[0]).exists()
        ):
            pinned_binary = shutil.which(harness)
            if pinned_binary is None:
                raise DaemonRequestError(
                    ipc_errors.HARNESS_BINARY_MISSING,
                    f"{harness} binary not found on PATH; install it (or fix "
                    f"PATH) before starting a {harness} connector",
                )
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
        if pinned_binary is not None:
            command = [os.path.abspath(pinned_binary)]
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
            canonical_cwd = pi_folder_now(cwd)
            if canonical_cwd is not None:
                cwd = canonical_cwd
                exclude_stored_pi_approval = retained is not None and cwd != retained.cwd
            elif requested_cwd is not None:
                raise DaemonRequestError(HarnessCwdMissingError.code, "Working directory is unavailable")
            else:
                exclude_stored_pi_approval = True
        create_params: JsonObject = {
            "name": name,
            "existing": "reuse",
            "harness": harness,
            "cwd": str(cwd),
            "member": requested_member or name,
        }
        if binding is None and requested_vendor is not None:
            create_params["provider"] = requested_vendor
        if requested_model is not None:
            create_params["model"] = requested_model
        inherited = retained.args if retained is not None else ()
        if harness == "pi" and (params.get("approve") is True or exclude_stored_pi_approval):
            dropped = {"--approve"} if still is not None else PI_APPROVAL
            inherited = tuple(arg for arg in inherited if arg not in dropped)
        args = list(params.get("args", inherited))
        if exclude_stored_pi_approval and requested_cwd is None:
            args = [arg for arg in args if arg != "--approve"]
        if params.get("approve") is True and "--approve" not in args:
            args.append("--approve")
        elif harness == "pi" and not PI_APPROVAL.intersection(args):
            args.extend(PI_APPROVAL.intersection(inherited))
        named = session_ref is not None
        if not named and retained is not None:
            session_ref = retained.session_ref
        if selected.model_binding is not None and session_ref is not None:
            from mobe.core.app.application.model_binding.admission import refuse_resume, saved_session_model
            asked = replace(selected, session_ref=session_ref)
            if saved_session_model(members, asked) != selected.model:
                refuse_resume(members, asked)
        final = replace(selected, cwd=str(cwd), args=tuple(args), session_ref=session_ref)
        from mobe.core.app.terminals.members import pi_session_holder, refuse_session_in_use

        holder = pi_session_holder(self, final, session_ref)
        if holder is not None and (named or still is not None):
            refuse_session_in_use(self, final, session_ref, holder)
        if not named and session_ref is not None and (
                holder is not None or not self._has_saved_session(final, session_ref)):
            final = replace(final, session_ref=None)
            session_ref = None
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
        if requested_vendor is not None:
            launch["modelProvider"] = requested_vendor
        if requested_model is not None:
            launch["model"] = requested_model
        elif retained is not None and retained.model_binding is None and "modelProvider" not in launch:
            launch.update({key: value for key, value in (
                ("model", retained.model), ("modelProvider", retained.model_provider),
            ) if value is not None})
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
        if still is not None and not still():
            return None
        return start_member(self, agent, launch, create_params,
                            final, existing_only=still is not None, retained=retained,
                            exclude_stored_pi_approval=exclude_stored_pi_approval,
                            promise_session=named or harness != "agy" or session_ref is None,
                            needs_models=selected.model_binding is not None and harness != "jev")


__all__ = ["_AgentStartMixin"]
