"""Claude, Pi, Codex, and packaged Jev harness processes."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .external import protocol as external_protocol
    from .external import Authority as ExternalAuthority
    from .terminal.recovery import reconcile_snapshot as reconcile_snapshot
    from .terminal.carrier import MemberCarrierBinding as MemberCarrierBinding
    from .capabilities import PLUGIN_KINDS as PLUGIN_KINDS
    from .capabilities import launch_model_selection_error as launch_model_selection_error
    from .capabilities import running_interactive_members as running_interactive_members
    from .capabilities import support as support
    from .runtime.ports import harness_desired_generation as harness_desired_generation
    from .runtime.interactive_env import STORED_MODEL_KEY_REFUSED as STORED_MODEL_KEY_REFUSED
    from .runtime.interactive_env import withheld_services_text as withheld_services_text
    from mobe.core.edge.adapters.harness.codex.app_server import CodexInteractiveAppServer as CodexInteractiveAppServer
    from mobe.core.runtime.harness.probe import ComboSpec as ComboSpec
    from mobe.core.runtime.harness.probe import ProbeRun as ProbeRun
    from mobe.core.runtime.harness.probe import ProbeRunner as ProbeRunner
    from mobe.core.runtime.harness.probe import RuntimeProber as RuntimeProber
    from mobe.core.runtime.harness.probe import classify_run as classify_run
    from mobe.core.runtime.harness.probe import probe_combinations as probe_combinations
    from mobe.core.runtime.harness.runtime.launcher import HarnessLauncher as HarnessLauncher
    from mobe.core.runtime.harness.runtime.ports import ConfirmHarnessMemberObservationCommand as ConfirmHarnessMemberObservationCommand
    from mobe.core.runtime.harness.runtime.ports import HarnessFailureNotice as HarnessFailureNotice
    from mobe.core.runtime.harness.runtime.ports import HarnessMemberObservationConfirmed as HarnessMemberObservationConfirmed
    from mobe.core.runtime.harness.runtime.launcher import is_streaming_spec as is_streaming_spec
    from mobe.core.edge.adapters.harness.python_worker import PythonHarnessProcess as PythonHarnessProcess
    from mobe.core.runtime.harness.streaming.process import SequentialTurnProcess as SequentialTurnProcess
    from mobe.core.runtime.harness.streaming.process import StreamingTurnProcess as StreamingTurnProcess
    from mobe.core.runtime.harness.turn_delivery.turn.turn_runtime import TurnRuntime as TurnRuntime

_EXPORTS = {
    "external_protocol": ("mobe.core.runtime.harness.external", "protocol"),
    "ExternalAuthority": ("mobe.core.runtime.harness.external", "Authority"),
    "reconcile_snapshot": ("mobe.core.runtime.harness.terminal.recovery", "reconcile_snapshot"),
    "MemberCarrierBinding": ("mobe.core.runtime.harness.terminal.carrier", "MemberCarrierBinding"),
    "PLUGIN_KINDS": ("mobe.core.runtime.harness.capabilities", "PLUGIN_KINDS"),
    "harness_desired_generation": ("mobe.core.runtime.harness.runtime.ports", "harness_desired_generation"),
    "launch_model_selection_error": ("mobe.core.runtime.harness.capabilities", "launch_model_selection_error"),
    "running_interactive_members": ("mobe.core.runtime.harness.capabilities", "running_interactive_members"),
    "support": ("mobe.core.runtime.harness.capabilities", "support"),
    "withheld_services_text": ("mobe.core.runtime.harness.runtime.interactive_env", "withheld_services_text"),
    "STORED_MODEL_KEY_REFUSED": ("mobe.core.runtime.harness.runtime.interactive_env", "STORED_MODEL_KEY_REFUSED"),
    'CodexInteractiveAppServer': ('mobe.core.edge.adapters.harness.codex.app_server', 'CodexInteractiveAppServer'),
    'ComboSpec': ('mobe.core.runtime.harness.probe', 'ComboSpec'),
    'ProbeRun': ('mobe.core.runtime.harness.probe', 'ProbeRun'),
    'ProbeRunner': ('mobe.core.runtime.harness.probe', 'ProbeRunner'),
    'RuntimeProber': ('mobe.core.runtime.harness.probe', 'RuntimeProber'),
    'classify_run': ('mobe.core.runtime.harness.probe', 'classify_run'),
    'probe_combinations': ('mobe.core.runtime.harness.probe', 'probe_combinations'),
    'HarnessLauncher': ('mobe.core.runtime.harness.runtime.launcher', 'HarnessLauncher'),
    'ConfirmHarnessMemberObservationCommand': ('mobe.core.runtime.harness.runtime.ports', 'ConfirmHarnessMemberObservationCommand'),
    'HarnessFailureNotice': ('mobe.core.runtime.harness.runtime.ports', 'HarnessFailureNotice'),
    'HarnessMemberObservationConfirmed': ('mobe.core.runtime.harness.runtime.ports', 'HarnessMemberObservationConfirmed'),
    'is_streaming_spec': ('mobe.core.runtime.harness.runtime.launcher', 'is_streaming_spec'),
    'PythonHarnessProcess': ('mobe.core.edge.adapters.harness.python_worker', 'PythonHarnessProcess'),
    'SequentialTurnProcess': ('mobe.core.runtime.harness.streaming.process', 'SequentialTurnProcess'),
    'StreamingTurnProcess': ('mobe.core.runtime.harness.streaming.process', 'StreamingTurnProcess'),
    'TurnRuntime': ('mobe.core.runtime.harness.turn_delivery.turn.turn_runtime', 'TurnRuntime'),
}

__all__ = [
    "external_protocol",
    "ExternalAuthority",
    "MemberCarrierBinding",
    "CodexInteractiveAppServer",
    "ComboSpec",
    "ConfirmHarnessMemberObservationCommand",
    "HarnessFailureNotice",
    "HarnessLauncher",
    "HarnessMemberObservationConfirmed",
    "PLUGIN_KINDS",
    "ProbeRun",
    "ProbeRunner",
    "PythonHarnessProcess",
    "RuntimeProber",
    "SequentialTurnProcess",
    "StreamingTurnProcess",
    "TurnRuntime",
    "classify_run",
    "harness_desired_generation",
    "is_streaming_spec",
    "launch_model_selection_error",
    "probe_combinations",
    "reconcile_snapshot",
    "running_interactive_members",
    "STORED_MODEL_KEY_REFUSED",
    "support",
    "withheld_services_text",
]


def __getattr__(name: str):
    try:
        module, symbol = _EXPORTS[name]
    except KeyError:
        raise AttributeError(name) from None
    from importlib import import_module

    value = getattr(import_module(module), symbol)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
