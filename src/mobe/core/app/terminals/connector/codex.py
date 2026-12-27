"""Start, adopt and observe a Codex member: one terminal that runs plain ``codex``.

Decision record (hc-only, #2465, 2026-12-25):
- Two references. The one in the generation's ``session-ref`` file is mobe's: it
  exists before the start and signs the member's inbox calls for the whole life of
  the terminal. ``session_ref`` is Codex's own session ID, for ``codex resume``.
- Codex's ID is looked for at each liveness check until it is found; the daemon's
  session-ref pass then stores it in the member's row. A program that ended keeps
  its row until that has happened. mobe never guesses between two sessions.
- A saved session whose file is missing gives way to a new one (#2542). The member's
  row keeps the old ID until the new one is known, so the launch file names the old
  one as ``replaced``: a restarted daemon must not take it for the running session.
- mobe follows no turns here. hc's state is all there is, and new messages are
  announced as for every other member.
"""

from contextlib import nullcontext
from dataclasses import replace
from functools import partial
import json
from pathlib import Path
from shutil import rmtree
from uuid import UUID, uuid4

from mobe.core.app.composition.cells.member_rows import member_start_text
from mobe.core.app.composition.cells.reconcile import launch_member_name
from mobe.core.app.plugins import codex_plan, load_manifest, materialize_codex_skill_root, selects_operator_skill
from mobe.core.runtime.harness import reconcile_snapshot
from mobe.core.runtime.ports import TerminalEvidence
from mobe.kernel import read_private_file, secure_private_directory, write_private_file_atomic

from ..members import member_launch_binding
from ..supervisor import HcNotWantedError, TerminalStopUnconfirmedError, terminal_user_folders
from .prepare import has_saved_session
from .process import MemberProcess, trust_warnings

_CHANNEL_PROMPT = (
    'A line that begins with [mobe] only says that a Harness Network message has arrived: call harness_read and handle '
    'all pending messages in order. Use harness_reply for requests and harness_ack for every message that needs no '
    'reply. A message stays unread until you do one of the two.'
)


class CodexMemberProcess(MemberProcess):
    def __init__(self, owner, supervisor, observed, spec, token, channel, directory):
        signing, _ = read_private_file(directory / 'session-ref', max_bytes=256)
        super().__init__(owner, supervisor, observed, replace(spec, session_ref=signing.decode()), token, channel,
                         directory)
        self.spec, self.session_ref = spec, spec.session_ref
        before = directory / 'sessions-before.json'
        self.sessions = {} if self.session_ref and not before.exists() else json.loads(before.read_text(encoding='utf-8'))
        if self.sessions.pop('replaced', None) == self.session_ref:
            self.session_ref = None

    def liveness(self):
        with self._lock:
            if not self._closed and self.session_ref is None:
                self._find_session()
            return super().liveness()

    def _find_session(self):
        from mobe.core.edge.adapters.harness.codex.interface import new_codex_sessions

        found = new_codex_sessions(**self.sessions)
        if not found:
            return
        taken = {row.session_ref for row in self.connector.desired.load().harnesses}
        unsure = False
        with self.connector._guard:
            for other in self.connector._processes:
                if other is not self and isinstance(other, CodexMemberProcess):
                    taken.add(other.session_ref)
                    unsure |= other.session_ref is None and all(
                        other.sessions[name] == self.sessions[name] for name in ('root', 'cwd'))
        found = [ref for ref in found if ref not in taken]
        if len(found) == 1 and not unsure:
            self.spec, self.session_ref = replace(self.spec, session_ref=found[0]), found[0]
            self.launch_warnings = ()
        elif found:
            self.launch_warnings = (
                'mobe cannot tell which Codex session belongs to this member, because more than one was started in '
                f'this folder: {", ".join(found)}. The next start begins a new conversation; to continue one, start '
                'the member with its session ID.',)


def _launch(owner, supervisor, key, spec, channel, launch, gateway, agent, session, launch_id, directory):
    from . import _launch_digest
    from mobe.core.edge.adapters.harness.codex.interface import codex_session_files, prepare_codex_terminal

    app = owner.app
    context = getattr(launch, 'runtime_context', None) or channel.runtime_context
    environment = dict(gateway if launch is None else launch.environment.for_exec())
    model_launch = launch if getattr(launch, 'model_execution', None) is not None else None
    cwd = Path(spec.cwd or app._agent_session_domains.agent.resolve_workspace_path(spec.name))
    continues = session is not None and has_saved_session(
        spec, session, context=context, environment=environment, cwd=cwd, bound=model_launch is not None)
    owner.require_promised(spec, session, continues)
    resumed = session if continues else None
    plan = codex_plan(load_manifest(channel.mobe_home), operator_skill=selects_operator_skill(agent))
    digest = _launch_digest(app, agent, spec, channel)
    signing = directory / 'session-ref'
    write_private_file_atomic(signing, channel.session_ref.encode(), exclusive=True)
    with app._agent_runtime_launch_custody(context) if launch is not None else nullcontext():
        command = prepare_codex_terminal(
            replace(spec, session_ref=resumed), context=context, cwd=cwd,
            command=spec.command or spec.resolved_command(('codex',)),
            environment=environment, session_ref=resumed, config_args=plan.config_args, full_access=channel.full_access,
            instructions='\n\n'.join(filter(None, (
                _CHANNEL_PROMPT, member_start_text(app, agent, launch_member_name(agent, spec))))),
            gateway_launch=model_launch,
            interactive_channel=dict(actor=channel.actor, mobe_home=channel.mobe_home, state_dir=channel.state_dir,
                                     session_ref_file=signing),
        )
        if plan.skill_dirs:
            materialize_codex_skill_root(plan.skill_dirs, Path(command.env['HOME']) / '.agents' / 'skills')
        root = command.env['CODEX_HOME']
        write_private_file_atomic(directory / 'sessions-before.json', json.dumps({
            'root': root, 'cwd': command.cwd, 'known': [path.name for path in codex_session_files(root)],
            **({} if continues else {'replaced': session})}).encode())
        terminal = supervisor.ensure_running_and_run_terminal(
            command.argv, agent_id=key.agent_id, member=key.member, role=key.role, spec_digest=digest,
            launch_id=launch_id, cwd=command.cwd, keep=False,
            env={**command.env, **terminal_user_folders(command.env, app.mobe_home)},
            wanted=lambda: not app.stop_event.is_set())
    observed = next((row for row in supervisor.member_snapshot(key) or ()
                     if row.ref == terminal.address and row.launch_id == launch_id.hex), None)
    if observed is None or observed.evidence is not TerminalEvidence.LIVE:
        raise RuntimeError('Codex did not reach a live terminal')
    owner.note_conversation(spec, session, continues)
    return observed, command.trust_question_expected is True


def _undo_launch(supervisor, key, launch_id, directory):
    rows = supervisor.member_snapshot(key)
    if rows is None:
        return
    for row in rows:
        if row.launch_id == launch_id.hex:
            if row.evidence is TerminalEvidence.UNKNOWN:
                raise TerminalStopUnconfirmedError("Cannot confirm Codex terminal state before undo")
            supervisor.stop_member_terminal(row, ended_only=row.evidence is TerminalEvidence.PROGRAM_ENDED)
    rmtree(directory)


def start_codex_member(owner, supervisor, key, spec, row, token, channel, launch, gateway, agent):
    app = owner.app
    snapshot = supervisor.member_snapshot(key)
    if snapshot is None:
        supervisor.ensure_running(wanted=lambda: not app.stop_event.is_set())
        snapshot = supervisor.member_snapshot(key)
    decision = reconcile_snapshot(key, 'running', snapshot)
    if decision.action == 'defer':
        raise RuntimeError('Cannot verify the current Codex terminal')
    session = spec.session_ref or (row.session_ref if row else None)
    running = replace(spec, session_ref=session, status='running')
    if decision.action == 'adopt':
        observed = next(item for item in snapshot if item.ref == decision.observed_ref)
        directory = app.state_dir / f'codex-member-{UUID(hex=observed.launch_id).hex}'
        supervisor.observe_existing_member(observed)
        binding, undo = None, None
    else:
        binding = member_launch_binding(app, owner.desired.load(), spec, token)
        launch_id = uuid4()
        directory = app.state_dir / f'codex-member-{launch_id.hex}'
        secure_private_directory(directory, create=True)
        undo = partial(_undo_launch, supervisor, key, launch_id, directory)
    process, asks = None, False
    try:
        if undo is not None:
            observed, asks = _launch(owner, supervisor, key, spec, channel, launch, gateway, agent, session, launch_id,
                                     directory)
        process = CodexMemberProcess(owner, supervisor, observed, running, token, channel, directory)
        process.launch_binding = binding
        process.trust_expected, process.trust_warnings = asks, trust_warnings(spec, asks)
        owner._register(process, decision.action != 'adopt')
    except BaseException as error:
        if process is not None:
            process.detach()
        if isinstance(error, HcNotWantedError):
            rmtree(directory)
        elif undo is not None:
            undo()
        raise
    owner._remove_dead(supervisor, snapshot)
    return process
