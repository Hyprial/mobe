# Decision record (#2466):
# - agy gets a home of its own per member, <agent home>/state/agy/<member>. The
#   agent's shared tool home would do for one member only, and an agent without a
#   config has none.
# - The session reference is mobe's name for the session. It signs the mobe tools
#   and stays the same until the agent is stopped. It is never an agy argument:
#   agy names its own conversations, and the terminal module decides whether one
#   is continued.
# - agy reports nothing to mobe itself; hc reports its state. The session file is
#   what a restarted daemon checks before it takes the terminal over.
# - The home of the member is not the user's, so its XDG folders are the standard
#   ones below it, also when the daemon's environment names folders of the user (#2808).
# - mobe's message tools must never wait at a permission dialog, so agy gets a rule
#   for each of them by name. One that the member's own rules deny gets none.
"""Prepare one agy member: its home, its private launch files and its command."""

import shutil
from dataclasses import dataclass
from pathlib import Path

from mobe.core.app.lifecycle.program_check import stop_then_start_text
from mobe.core.edge.adapters.harness.agy.interface import prepare_agy_terminal
from mobe.core.runtime.ports.interface import MOBE_MESSAGE_TOOLS
from mobe.kernel import secure_private_directory, write_private_file_atomic

from ..supervisor import terminal_user_folders


@dataclass
class AgyMemberLaunch:
    argv: tuple[str, ...]
    environment: dict[str, str]
    directory: Path
    cwd: Path
    startup_warnings: tuple[str, ...]

    def cleanup(self):
        shutil.rmtree(self.directory)


def prepare_agy_member(spec, *, member, channel, context, environment, cwd, session_ref, directory,
                       start_text=None):
    agent_home = environment.get('MOBE_AGENT_DIR')
    if not agent_home:
        raise ValueError('agy needs the private home of this agent, and it does not exist')
    if Path(member).name != member or member == '..':
        raise ValueError('agy needs a member name that is a valid folder name')
    command = spec.command or spec.resolved_command(('agy',))
    executable = shutil.which(command[0], path=environment.get('PATH'))
    if executable is None:
        raise ValueError('agy was not found; install agy and start the agent again')
    if len(command) != 1:
        raise ValueError('The agy terminal does not take the arguments in the saved start command. To start without '
                         f'them, note first that {stop_then_start_text("agy", spec.name, member)}')
    home = secure_private_directory(Path(agent_home) / 'state' / 'agy' / member, create=True)
    server = dict(channel.mcp_server)
    server['env'] = {**server.get('env', {}), 'MOBE_WORKER_SESSION_REF': session_ref}
    refused = set(channel.disallowed_tools)
    denied = tuple(tool for tool in MOBE_MESSAGE_TOOLS
                   if refused & {'mcp__mobe', 'mcp__mobe__*', f'mcp__mobe__{tool}'})
    shared = getattr(context, 'shared_credential', None)
    launch = prepare_agy_terminal(
        spec, actor=channel.actor, session_ref=session_ref, executable=Path(executable), cwd=cwd, home=home,
        native_root=Path(agent_home) / 'secrets' / 'native' / 'agy',
        shared_token=None if shared is None else shared.target_path,
        mobe_home=channel.mobe_home, state_dir=channel.state_dir, mcp_server=server,
        start_text=start_text, denied_tools=denied,
        allowed_tools=tuple(tool for tool in MOBE_MESSAGE_TOOLS if tool not in denied),
    )
    secure_private_directory(directory.parent, create=True)
    directory.mkdir(mode=0o700)
    try:
        write_private_file_atomic(directory / 'session-ref', session_ref.encode(), exclusive=True)
    except BaseException:
        shutil.rmtree(directory)
        raise
    own = {**launch.environment, **terminal_user_folders(launch.environment, channel.mobe_home)}
    return AgyMemberLaunch(
        launch.argv, {**own, 'MOBE_WORKER_SESSION_REF': session_ref}, directory, launch.cwd, launch.warnings,
    )
