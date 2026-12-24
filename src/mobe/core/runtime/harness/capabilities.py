"""Harness capability declarations: the single source of truth.

One honest entry per harness describing what the runtime can actually do
tonight.  Jev is a worker inside the daemon; every other harness runs in a
terminal (#2464), so the harness alone names the row.  Consumers query this table instead of scattering
``if harness == "claude"`` predicates; unlocking a capability in a later
phase means changing this table and its tests in the same PR, so capability
changes are explicit and reviewable.

Explicit launch model selections
use the runtime's model selection validator.
"""

from __future__ import annotations

from mobe.kernel import Capability, SupportLevel  # MP-3 import-back (symbols extracted to kernel)

from dataclasses import dataclass
from collections.abc import Iterable
from mobe.core.runtime.ports.interface import (
    HarnessConcurrency as HarnessConcurrency,
    concurrency as concurrency,
)
from mobe.kernel import DECLARED_HARNESSES as DECLARED_HARNESSES, HarnessLaunchSpec


PLUGIN_KINDS = frozenset({"mcp", "skill", "pi-extension", "claude-plugin"})

WHOLE_SESSION_SOURCES = frozenset({"claude-channel", "pi-extension"})
"""Installed-producer session sources whose observations cover the whole turn.

Only the Claude channel and the Pi extension install real producers today, so
only those sources make a cell's contact scope ``whole-session``; every other
source counts carrier deliveries only.
"""


@dataclass(frozen=True, slots=True)
class CapabilitySupport:
    level: SupportLevel
    mechanism: str | None = None  # channel | extension | app_server
    note: str | None = None  # required for DEGRADED: state what is lost
    plugin_kinds: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.mechanism is not None and self.mechanism not in _KNOWN_MECHANISMS:
            raise ValueError(f"unknown mechanism {self.mechanism!r}")
        if self.level is SupportLevel.DEGRADED and not self.note:
            raise ValueError("degraded support must note what is lost")
        if not self.plugin_kinds <= PLUGIN_KINDS:
            raise ValueError(f"unknown plugin kinds {self.plugin_kinds - PLUGIN_KINDS}")


_KNOWN_MECHANISMS = frozenset(
    {
        "channel",
        "app_server",
        "extension",
        "python_worker",
        "launch_args",
    }
)


def _native(
    mechanism: str | None = None, *, plugin_kinds: frozenset[str] = frozenset()
) -> CapabilitySupport:
    return CapabilitySupport(
        SupportLevel.NATIVE, mechanism, plugin_kinds=plugin_kinds
    )


def _degraded(
    mechanism: str | None,
    note: str,
    *,
    plugin_kinds: frozenset[str] = frozenset(),
) -> CapabilitySupport:
    return CapabilitySupport(
        SupportLevel.DEGRADED, mechanism, note, plugin_kinds
    )


def _unsupported(note: str | None = None) -> CapabilitySupport:
    return CapabilitySupport(SupportLevel.UNSUPPORTED, None, note)


# Keys present per row only where they apply ("-" in the design table
# means the key is omitted).  Values are tonight's honest baseline.
_DECLARATIONS: dict[str, dict[Capability, CapabilitySupport]] = {
    "claude": {
        Capability.INTERACTIVE_ATTACH: _native("channel"),
        Capability.WAKE_PUSH: _native("channel"),
        Capability.PROACTIVE_SEND: _native("channel"),  # harness-* MCP tools
        Capability.SESSION_LIFECYCLE: _native(),
        Capability.TOOL_INJECTION: _native("channel"),
        Capability.PLUGIN_INJECTION: _native(
            "channel",
            plugin_kinds=frozenset({"mcp", "skill", "claude-plugin"}),
        ),
        Capability.TURN_CONTROL: _native(),  # SDK interrupt on the managed path
        Capability.MODEL_SELECT: _native("channel"),
        Capability.PERMISSION_SET: _degraded(
            "launch_args",
            "the member's cell policy reaches the TUI as launch settings; there is "
            "no acknowledgement handshake, allow means the TUI stops asking rather "
            "than a ceiling, and a policy change restarts the TUI",
        ),
    },
    "pi": {
        Capability.INTERACTIVE_ATTACH: _native("extension"),
        Capability.WAKE_PUSH: _native(
            "extension"
        ),  # carrier polls and injects sendUserMessage(followUp)
        Capability.PROACTIVE_SEND: _native(
            "extension"
        ),  # harness_send via the bundled bridge toolset
        Capability.SESSION_LIFECYCLE: _native(
            "extension"
        ),  # the launcher owns --session-id (sanitized at the boundary)
        Capability.TOOL_INJECTION: _native(
            "extension"
        ),  # -e pi_harness_attach.ts carries the harness_* toolset
        Capability.PLUGIN_INJECTION: _native(
            "extension",
            plugin_kinds=frozenset({"skill", "pi-extension"}),
        ),  # --skill / --extension are session-scoped
        Capability.MODEL_SELECT: _native("extension"),
        Capability.PERMISSION_SET: _unsupported(
            "interactive pi policy is operator-owned"
        ),
    },
    "codex": {
        Capability.INTERACTIVE_ATTACH: _native("app_server"),
        Capability.WAKE_PUSH: _native("app_server"),
        # the carrier delivers summaries; the model replies through the thread's mobe MCP
        # Native only while the session runs with on-request approvals: under
        # `-a never` codex refuses every MCP tool call. The interactive launch
        # pins on-request and rejects `-a never`/bypass (ruling 77); the TUI user approves.
        Capability.PROACTIVE_SEND: _native("app_server"),
        Capability.SESSION_LIFECYCLE: CapabilitySupport(
            SupportLevel.NATIVE,
            "app_server",
            note=(
                "Linux verified adoption of the live TUI and app-server on the same thread "
                "after an orderly daemon restart, with local viewer detach/reconnect. "
                "macOS UNKNOWN pending the same restart and viewer checks on a native macOS PTY. "
                "Windows UNKNOWN pending verified local IPC and terminal handoff, "
                "and the same checks on a native Windows console."
            ),
        ),
        # same on-request approval condition as PROACTIVE_SEND above
        Capability.TOOL_INJECTION: _native("app_server"),
        Capability.PLUGIN_INJECTION: _degraded(
            "app_server",
            "session-scoped MCP servers are supported; skills and extensions are not",
            plugin_kinds=frozenset({"mcp"}),
        ),
        Capability.TURN_CONTROL: _unsupported(),
        Capability.MODEL_SELECT: _native("app_server"),
        Capability.PERMISSION_SET: _unsupported(
            "interactive codex policy is operator-owned"
        ),
    },
    "jev": {
        Capability.HEADLESS_EXEC: _native("python_worker"),
        Capability.WAKE_PUSH: _native("python_worker"),
        Capability.PROACTIVE_SEND: _unsupported(),
        Capability.SESSION_LIFECYCLE: _unsupported("stateless calls"),
        Capability.TOOL_INJECTION: _unsupported(),
        Capability.PLUGIN_INJECTION: _unsupported(),
        Capability.TURN_CONTROL: _unsupported(),
        Capability.EVENT_STREAM: _native("python_worker"),
        Capability.MODEL_SELECT: _native("python_worker"),
        Capability.PERMISSION_SET: _unsupported("jev has no tool surface"),
    },
    "agy": {
        Capability.INTERACTIVE_ATTACH: _unsupported(
            "agy interactive TUI attach is deferred to phase 2 after cell-org I5-3"
        ),
        Capability.WAKE_PUSH: _unsupported(
            "agy interactive TUI attach is deferred to phase 2 after cell-org I5-3"
        ),
        Capability.PROACTIVE_SEND: _unsupported(
            "agy interactive TUI attach is deferred to phase 2 after cell-org I5-3"
        ),
        Capability.SESSION_LIFECYCLE: _unsupported(
            "agy interactive TUI attach is deferred to phase 2 after cell-org I5-3"
        ),
        Capability.TOOL_INJECTION: _unsupported(
            "agy interactive TUI attach is deferred to phase 2 after cell-org I5-3"
        ),
        Capability.PLUGIN_INJECTION: _unsupported(
            "agy interactive TUI attach is deferred to phase 2 after cell-org I5-3"
        ),
        Capability.TURN_CONTROL: _unsupported(
            "agy interactive TUI attach is deferred to phase 2 after cell-org I5-3"
        ),
        Capability.EVENT_STREAM: _unsupported(
            "agy interactive TUI attach is deferred to phase 2 after cell-org I5-3"
        ),
        Capability.MODEL_SELECT: _unsupported(
            "agy interactive TUI attach is deferred to phase 2 after cell-org I5-3"
        ),
        Capability.PERMISSION_SET: _unsupported(
            "agy interactive TUI attach is deferred to phase 2 after cell-org I5-3"
        ),
    },
}

def worker_spec(
    specs: Iterable[HarnessLaunchSpec], name: str, *, excluding: str | None = None
) -> HarnessLaunchSpec | None:
    """Resolve one worker, never an adapter or an ambiguous legacy name."""
    matches = [spec for spec in specs if spec.name == name
               and spec.harness in DECLARED_HARNESSES and spec.harness != excluding]
    return matches[0] if len(matches) == 1 else None


def running_interactive_members(
    specs: Iterable[HarnessLaunchSpec],
) -> tuple[HarnessLaunchSpec, ...]:
    """Every running interactive member launch row; adapters never match."""
    return tuple(spec for spec in specs if not spec.headless
                 and spec.status == "running" and spec.harness in DECLARED_HARNESSES)


def declare(harness: str, *, headless: bool | None = None) -> dict[Capability, CapabilitySupport]:
    """The capability row for one harness.

    Raises ``KeyError`` for a harness with no declared row (lark is an
    adapter, not a harness, and is deliberately absent tonight).  ``headless``
    is ignored: the command line still passes it.
    """

    return dict(_DECLARATIONS[harness])


def support(harness: str, *, capability: Capability) -> CapabilitySupport | None:
    """One capability's support, or None for an unknown kind or capability."""

    return _DECLARATIONS.get(harness, {}).get(capability)


def launch_model_selection_error(
    harness: str,
    model_vendor: str | None,
    model: str | None,
    *,
    context: str | None = None,
) -> str | None:
    """Return the diagnostic for an invalid explicit launch selection."""

    from .model_provider import ModelProviderError, validate_model_selection

    try:
        validate_model_selection(harness, model_vendor, model, context=context)
    except ModelProviderError as error:
        return str(error)
    return None
