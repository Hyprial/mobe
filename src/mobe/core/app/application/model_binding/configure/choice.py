"""Choosing a model for an Agent that waited for one (#3026).

The earlier program ends before anything is saved, because it still runs on its own sign-in.
Only then its start record is set to stopped without its conversation; folder and arguments
stay, and no file is touched.  When the end is not certain nothing changes and the user can try
again.  It is not a stop of the Agent: one that fails halfway loses the launch of the record.

Proof of the end: hc only asks the program to leave, so its terminal can be gone before it.
The process number and birth time are read before the stop, and that process must be gone and
hc must list no running terminal of it, within ``END_SECONDS``.  hc itself ends with its last
terminal, so no answer after the stop is no doubt.  A program without the two is not touched.
One that did not end in time stays in ``_programs_ending``: hc may have forgotten it by the
next try.  ``_program_ended`` and its helpers are the one place that decides this.

A daemon that ends, or a save refused, after that leaves a stopped Agent that still waits.
"""

from dataclasses import replace
from time import monotonic

from mobe.core.app.terminals.client import HcTransportError
from mobe.core.runtime.agent.interface import refuse
from mobe.core.runtime.ports import MemberTerminalKey, TerminalEvidence
from mobe.error import codes
from mobe.kernel import probe_process, process_birth_identity, process_exited_unreaped
from ..waiting import waits_for_model

ENDED = (TerminalEvidence.PROGRAM_ENDED, TerminalEvidence.HOST_LOST)
HOST_SECONDS = 20.0
END_SECONDS = 10.0
NOT_SAVED = "模型没有保存：还不能确定这个 Agent 的旧程序已经结束。旧的设置没有变，请稍后再试。"


def _still_there(pid, birth):
    if process_exited_unreaped(pid, birth):
        return False
    try:
        probe_process(pid)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return process_birth_identity(pid) in (birth, None)


def _program_ended(app, key):
    from mobe.core.app.terminals.members import _start_host, member_supervisor

    host = member_supervisor(app)
    ending = app.__dict__.setdefault("_programs_ending", {})
    found = () if host.core_absent() else host.member_snapshot(key)
    if found is None:
        until = monotonic() + HOST_SECONDS
        _start_host(app, host, lambda: not app.stop_event.is_set() and monotonic() < until)
        found = host.member_snapshot(key)
    if found is None:
        return False
    running = [item for item in found if item.evidence not in ENDED]
    programs = [*ending.get(key, ()), *(
        (item.process_pid, process_birth_identity(item.process_pid) if item.process_pid else None) for item in running)]
    if any(birth is None for _, birth in programs):
        return False
    ending[key] = programs
    _stop(app, running)
    until = monotonic() + END_SECONDS
    while any(_still_there(*program) for program in programs) or any(
            item.evidence not in ENDED for item in host.member_snapshot(key) or ()):
        if monotonic() >= until or app.stop_event.wait(0.05):
            return False
    if running:
        _stop(app, host.member_snapshot(key) or ())
    del ending[key]
    return True


def _stop(app, running):
    """hc may refuse to forget a terminal whose program still leaves; asked again afterwards, it forgets it."""
    for observed in running:
        try:
            app._member_terminal_connector.stop_observed(observed)
        except (HcTransportError, RuntimeError) as error:
            app._log("info", "daemon", "agent.model.stop_unclear", error=str(error)[:300])


def _end(app, agent, row):
    from mobe.core.app.terminals.members import launch_resource_token, shelve_member_launch

    key = MemberTerminalKey(agent.agent_id, row.member or row.name, "tui")
    if row.status == "running" or key in getattr(app, "_programs_ending", {}):
        try:
            ended = _program_ended(app, key)
        except Exception as error:  # noqa: BLE001 - whatever failed, the end is not certain and nothing is saved
            app._log("warn", "daemon", "agent.model.old_program_not_ended", errorType=type(error).__name__, error=str(error)[:300])
            ended = False
        if not ended:
            refuse(codes.MODEL_CONFIGURATION_INCOMPLETE, "old-program-running", message=NOT_SAVED)
    desired = app.desired_state
    if not shelve_member_launch(app, row, launch_resource_token(desired.load(), row)):
        desired.mark_harness_stopped(row.harness, row.name, row.member)
    desired.confirm_terminal_end(launch_resource_token(desired.load(), row))
    desired.upsert_harness(replace(row, session_ref=None))


def end_before_saving(app, agent, coordinator):
    """Let *coordinator* end what waited once the model is accepted; returns the list of those records."""
    from mobe.core.app.composition.cells.reconcile import launch_member_name

    authorize, waited = coordinator.authorize, []

    def accepted(configuration):
        authorize(configuration)
        for row in app.desired_state.load().harnesses:
            if (row.name == agent.actor and launch_member_name(agent, row) == coordinator.member
                    and waits_for_model(app, row)):
                _end(app, agent, row)
                waited.append(row)

    coordinator.authorize = accepted
    return waited
