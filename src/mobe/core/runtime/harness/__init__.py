"""Claude, Pi, Codex, and packaged Jev harness processes."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .terminal.recovery import reconcile_snapshot as reconcile_snapshot
    from .terminal.carrier import MemberCarrierBinding as MemberCarrierBinding
    from .terminal.carrier import MemberCarrierReports as MemberCarrierReports
    from .capabilities import PLUGIN_KINDS as PLUGIN_KINDS
    from .capabilities import launch_model_selection_error as launch_model_selection_error
    from .capabilities import running_interactive_members as running_interactive_members
    from .capabilities import support as support
    from .runtime.ports import harness_desired_generation as harness_desired_generation
    from .runtime.interactive_env import safe_gateway_setting as safe_gateway_setting
    from mobe.core.edge.adapters.harness.agent_sdk import ClaudeAgentSdkProcess as ClaudeAgentSdkProcess
    from mobe.core.edge.adapters.harness.codex.client import CodexAppServerClient as CodexAppServerClient
    from mobe.core.edge.adapters.harness.codex.client import CodexAppServerProcess as CodexAppServerProcess
    from mobe.core.edge.adapters.harness.codex.app_server import CodexInteractiveAppServer as CodexInteractiveAppServer
    from mobe.core.edge.adapters.harness.codex.carrier import CodexInteractiveCarrier as CodexInteractiveCarrier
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
    from mobe.core.runtime.harness.runtime.ports import HarnessReplacementPrepared as HarnessReplacementPrepared
    from mobe.core.runtime.harness.runtime.ports import PrepareHarnessReplacementCommand as PrepareHarnessReplacementCommand
    from mobe.core.runtime.harness.runtime.ports import REPLACEMENT_OVERTAKEN as REPLACEMENT_OVERTAKEN
    from mobe.core.runtime.harness.runtime.ports import REPLACEMENT_OVERTAKEN_CODE as REPLACEMENT_OVERTAKEN_CODE
    from mobe.core.runtime.harness.runtime.launcher import is_streaming_spec as is_streaming_spec
    from mobe.core.edge.adapters.harness.pi.rpc_client import PiRpcClient as PiRpcClient
    from mobe.core.edge.adapters.harness.pi.rpc_process import PiRpcProcess as PiRpcProcess
    from mobe.core.edge.adapters.harness.python_worker import PythonHarnessProcess as PythonHarnessProcess
    from mobe.core.runtime.harness.streaming.process import SequentialTurnProcess as SequentialTurnProcess
    from mobe.core.runtime.harness.streaming.process import StreamingTurnProcess as StreamingTurnProcess
    from mobe.core.runtime.harness.turn_delivery.turn.turn_runtime import TurnRuntime as TurnRuntime

_EXPORTS = {
    "reconcile_snapshot": ("mobe.core.runtime.harness.terminal.recovery", "reconcile_snapshot"),
    "MemberCarrierBinding": ("mobe.core.runtime.harness.terminal.carrier", "MemberCarrierBinding"),
    "MemberCarrierReports": ("mobe.core.runtime.harness.terminal.carrier", "MemberCarrierReports"),
    "PLUGIN_KINDS": ("mobe.core.runtime.harness.capabilities", "PLUGIN_KINDS"),
    "harness_desired_generation": ("mobe.core.runtime.harness.runtime.ports", "harness_desired_generation"),
    "launch_model_selection_error": ("mobe.core.runtime.harness.capabilities", "launch_model_selection_error"),
    "running_interactive_members": ("mobe.core.runtime.harness.capabilities", "running_interactive_members"),
    "support": ("mobe.core.runtime.harness.capabilities", "support"),
    "safe_gateway_setting": ("mobe.core.runtime.harness.runtime.interactive_env", "safe_gateway_setting"),
    'ClaudeAgentSdkProcess': ('mobe.core.edge.adapters.harness.agent_sdk', 'ClaudeAgentSdkProcess'),
    'CodexAppServerClient': ('mobe.core.edge.adapters.harness.codex.client', 'CodexAppServerClient'),
    'CodexAppServerProcess': ('mobe.core.edge.adapters.harness.codex.client', 'CodexAppServerProcess'),
    'CodexInteractiveAppServer': ('mobe.core.edge.adapters.harness.codex.app_server', 'CodexInteractiveAppServer'),
    'CodexInteractiveCarrier': ('mobe.core.edge.adapters.harness.codex.carrier', 'CodexInteractiveCarrier'),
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
    'HarnessReplacementPrepared': ('mobe.core.runtime.harness.runtime.ports', 'HarnessReplacementPrepared'),
    'REPLACEMENT_OVERTAKEN': ('mobe.core.runtime.harness.runtime.ports', 'REPLACEMENT_OVERTAKEN'),
    'REPLACEMENT_OVERTAKEN_CODE': ('mobe.core.runtime.harness.runtime.ports', 'REPLACEMENT_OVERTAKEN_CODE'),
    'PrepareHarnessReplacementCommand': ('mobe.core.runtime.harness.runtime.ports', 'PrepareHarnessReplacementCommand'),
    'is_streaming_spec': ('mobe.core.runtime.harness.runtime.launcher', 'is_streaming_spec'),
    'PiRpcClient': ('mobe.core.edge.adapters.harness.pi.rpc_client', 'PiRpcClient'),
    'PiRpcProcess': ('mobe.core.edge.adapters.harness.pi.rpc_process', 'PiRpcProcess'),
    'PythonHarnessProcess': ('mobe.core.edge.adapters.harness.python_worker', 'PythonHarnessProcess'),
    'SequentialTurnProcess': ('mobe.core.runtime.harness.streaming.process', 'SequentialTurnProcess'),
    'StreamingTurnProcess': ('mobe.core.runtime.harness.streaming.process', 'StreamingTurnProcess'),
    'TurnRuntime': ('mobe.core.runtime.harness.turn_delivery.turn.turn_runtime', 'TurnRuntime'),
}

__all__ = [
    "MemberCarrierBinding",
    "MemberCarrierReports",
    "ClaudeAgentSdkProcess",
    "CodexAppServerClient",
    "CodexAppServerProcess",
    "CodexInteractiveAppServer",
    "CodexInteractiveCarrier",
    "ComboSpec",
    "ConfirmHarnessMemberObservationCommand",
    "HarnessFailureNotice",
    "HarnessLauncher",
    "HarnessMemberObservationConfirmed",
    "HarnessReplacementPrepared",
    "PLUGIN_KINDS",
    "PiRpcClient",
    "PiRpcProcess",
    "PrepareHarnessReplacementCommand",
    "ProbeRun",
    "ProbeRunner",
    "PythonHarnessProcess",
    "REPLACEMENT_OVERTAKEN",
    "REPLACEMENT_OVERTAKEN_CODE",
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
    "safe_gateway_setting",
    "support",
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
