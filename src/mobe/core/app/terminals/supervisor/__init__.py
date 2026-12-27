"""Private hc core supervision."""

from .environment import HcSocketPathTooLongError
from .environment import build_private_hc_environment
from .environment import terminal_user_folders
from .environment import validate_hc_socket_paths
from .environment import write_private_hc_config
from .naming import member_terminal_labels
from .naming import member_terminal_name
from .naming import parse_member_terminal_labels
from .naming import reconcile_orphan_terminals
from .supervisor import HcGenerationIncompatibleError
from .supervisor import HcNotWantedError
from .supervisor import PrivateCoreSupervisor
from .supervisor import SupervisorSnapshot
from .supervisor import TerminalStopRefusedError
from .supervisor import TerminalStopUnconfirmedError

__all__ = [
    "HcGenerationIncompatibleError",
    "HcNotWantedError",
    "HcSocketPathTooLongError",
    "PrivateCoreSupervisor",
    "SupervisorSnapshot",
    "TerminalStopRefusedError",
    "TerminalStopUnconfirmedError",
    "build_private_hc_environment",
    "member_terminal_labels",
    "member_terminal_name",
    "parse_member_terminal_labels",
    "reconcile_orphan_terminals",
    "terminal_user_folders",
    "validate_hc_socket_paths",
    "write_private_hc_config",
]
