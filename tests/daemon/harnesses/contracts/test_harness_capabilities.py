"""Capability declaration table tests (design §2.4).

The table is the single source of truth for what each (harness, mode) pair
can do.  These tests lock tonight's honest baseline: unlocking a capability
later requires changing the table and these assertions in the same PR.
"""

from __future__ import annotations

import importlib

import pytest

from mobe.core.runtime.harness.capabilities import (
    CapabilitySupport,
    declare,
    support,
)

from mobe.kernel import SupportLevel

from mobe.kernel import Capability

EXPECTED_ROWS = {
    ("claude", False),
    ("claude", True),
    ("pi", False),
    ("pi", True),
    ("codex", False),
    ("codex", True),
    ("jev", False),
    ("jev", True),
    ("agy", False),
    ("agy", True),
}

KNOWN_MECHANISMS = frozenset(
    {
        "channel",
        "agent_sdk",
        "rpc",
        "app_server",
        "extension",
        "python_worker",
        "acp",
        "launch_args",
    }
)

# Mechanism -> implementation symbols that must exist (declaration drift
# guard: a native/degraded claim must link to real code).
MECHANISM_IMPLEMENTATIONS = {
    "channel": [
        ("mobe.core.edge.adapters.harness.claude.terminal", "prepare_claude_terminal"),
        ("mobe.core.edge.api.mcp.channel", "serve_channel_stdio"),
    ],
    "agent_sdk": [("mobe.core.edge.adapters.harness.agent_sdk", "ClaudeAgentSdkProcess")],
    "rpc": [("mobe.core.edge.adapters.harness.pi.rpc_process", "PiRpcProcess")],
    "app_server": [
        ("mobe.core.edge.adapters.harness.codex", "CodexAppServerProcess"),
        ("mobe.core.edge.adapters.harness.codex.interface", "prepare_codex_terminals"),
    ],
    "extension": [
        ("mobe.core.edge.adapters.harness.pi.interface", "prepare_pi_terminal"),
        ("mobe.core.edge.adapters.harness.pi", "PI_HARNESS_ATTACH_EXTENSION"),
    ],
    "python_worker": [("mobe.core.edge.adapters.harness.python_worker", "PythonHarnessProcess")],
    "acp": [("mobe.core.edge.adapters.harness.agy", "AgyAcpProcess")],
    "launch_args": [
        ("mobe.core.edge.adapters.harness.claude.terminal", "prepare_claude_terminal"),
        ("mobe.core.edge.adapters.harness.agy.interface", "prepare_agy_terminal"),
    ],
}


def test_every_declared_row_is_one_of_the_expected_pairs() -> None:
    for harness in ("claude", "pi", "codex", "jev", "agy"):
        for headless in (False, True):
            row = declare(harness, headless=headless)
            assert isinstance(row, dict)
            assert row  # no empty rows


def test_rows_are_complete_and_well_formed() -> None:
    for harness, headless in EXPECTED_ROWS:
        row = declare(harness, headless=headless)
        for capability, entry in row.items():
            assert capability in Capability
            assert entry.level in SupportLevel
            assert entry.mechanism in KNOWN_MECHANISMS | {None}
            if entry.level is SupportLevel.DEGRADED:
                assert entry.note, "degraded entries must note what is lost"


def test_capability_support_rejects_unknown_mechanism() -> None:
    with pytest.raises(ValueError, match="unknown mechanism"):
        CapabilitySupport(SupportLevel.NATIVE, "smoke-signals")


def test_capability_support_requires_note_when_degraded() -> None:
    with pytest.raises(ValueError, match="must note"):
        CapabilitySupport(SupportLevel.DEGRADED, "channel")


def test_declared_mechanisms_have_implementation_symbols() -> None:
    used = {
        entry.mechanism
        for harness, headless in EXPECTED_ROWS
        for entry in declare(harness, headless=headless).values()
        if entry.mechanism is not None and entry.level is not SupportLevel.UNSUPPORTED
    }
    assert used <= KNOWN_MECHANISMS
    for mechanism in sorted(used):
        for module_name, symbol in MECHANISM_IMPLEMENTATIONS[mechanism]:
            module = importlib.import_module(module_name)
            assert hasattr(module, symbol), f"{module_name}.{symbol} missing"


def test_undeclared_harness_raises() -> None:
    # lark is an adapter, not a harness, and has no row tonight.
    with pytest.raises(KeyError):
        declare("lark", headless=True)
    with pytest.raises(KeyError):
        declare("user-proxy", headless=True)


def test_jev_declares_a_bounded_python_worker() -> None:
    from mobe.core.runtime.harness.capabilities import HarnessConcurrency, concurrency

    jev = support("jev", headless=True, capability=Capability.HEADLESS_EXEC)
    assert jev is not None and jev.level is SupportLevel.NATIVE
    assert jev.mechanism == "python_worker"
    assert concurrency("jev", headless=True) == HarnessConcurrency("pool", 10)


# --- Golden baseline assertions (change table + tests together to unlock) ---


def test_golden_cc_interactive_attach_is_channel() -> None:
    entry = support(
        "claude", headless=False, capability=Capability.INTERACTIVE_ATTACH
    )
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "channel"


@pytest.mark.parametrize(
    "capability",
    [
        Capability.INTERACTIVE_ATTACH,
        Capability.WAKE_PUSH,
        Capability.PROACTIVE_SEND,
        Capability.TOOL_INJECTION,
    ],
)
def test_golden_pi_interactive_attach_capabilities_are_extension(
    capability: Capability,
) -> None:
    """Unlocked by feat/tui-attach: the pi_harness_attach.ts carrier plus the
    generalized daemon carrier protocol (register/refresh/heartbeat over the
    closed SESSION_CARRIER_SOURCES set) make the interactive pi session a
    first-class Harness citizen."""

    entry = support("pi", headless=False, capability=capability)
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "extension"


def test_golden_pi_interactive_session_lifecycle_is_extension() -> None:
    entry = support("pi", headless=False, capability=Capability.SESSION_LIFECYCLE)
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "extension"


def test_golden_cc_interactive_permission_set_is_launch_args() -> None:
    """S9 item G (ruling R15): the member's cell policy reaches the Claude TUI
    as launch settings. There is no acknowledgement handshake, "allow" means
    the TUI stops asking rather than a ceiling, and a policy change restarts
    the TUI, so the entry is degraded and names those costs."""

    entry = support("claude", headless=False, capability=Capability.PERMISSION_SET)
    assert entry is not None
    assert entry.level is SupportLevel.DEGRADED
    assert entry.mechanism == "launch_args"
    assert entry.note is not None
    for cost in ("acknowledgement", "stops asking", "restarts"):
        assert cost in entry.note


def test_golden_cc_headless_permission_set_stays_native_agent_sdk() -> None:
    entry = support("claude", headless=True, capability=Capability.PERMISSION_SET)
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "agent_sdk"


def test_golden_cc_headless_exec_is_agent_sdk() -> None:
    entry = support("claude", headless=True, capability=Capability.HEADLESS_EXEC)
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "agent_sdk"


def test_golden_pi_headless_exec_is_rpc() -> None:
    entry = support("pi", headless=True, capability=Capability.HEADLESS_EXEC)
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "rpc"


@pytest.mark.parametrize(
    "capability",
    [
        Capability.HEADLESS_EXEC,
        Capability.WAKE_PUSH,
        Capability.TURN_CONTROL,
        Capability.EVENT_STREAM,
    ],
)
def test_golden_codex_headless_app_server_capabilities_are_native(
    capability: Capability,
) -> None:
    entry = support("codex", headless=True, capability=capability)
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "app_server"


def test_golden_codex_session_lifecycle_resumes_across_daemon_restart() -> None:
    entry = support(
        "codex", headless=True, capability=Capability.SESSION_LIFECYCLE
    )
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "app_server"


def test_golden_codex_interactive_attach_is_app_server() -> None:
    entry = support(
        "codex", headless=False, capability=Capability.INTERACTIVE_ATTACH
    )
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "app_server"


def test_agy_attaches_through_its_launch_and_says_when_a_conversation_is_lost() -> None:
    attach = support("agy", headless=False, capability=Capability.INTERACTIVE_ATTACH)
    session = support("agy", headless=False, capability=Capability.SESSION_LIFECYCLE)
    assert attach is not None and (attach.level, attach.mechanism) == (SupportLevel.NATIVE, "launch_args")
    assert session is not None and session.level is SupportLevel.DEGRADED


def test_golden_codex_interactive_wake_push_is_app_server() -> None:
    entry = support("codex", headless=False, capability=Capability.WAKE_PUSH)
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "app_server"


@pytest.mark.parametrize(
    ("harness", "level", "mechanism", "plugin_kinds"),
    (
        (
            "claude",
            SupportLevel.NATIVE,
            "channel",
            frozenset({"mcp", "skill", "claude-plugin"}),
        ),
        (
            "pi",
            SupportLevel.NATIVE,
            "extension",
            frozenset({"skill", "pi-extension"}),
        ),
        ("codex", SupportLevel.DEGRADED, "app_server", frozenset({"mcp"})),
    ),
)
def test_golden_interactive_plugin_injection_is_declared_once(
    harness: str,
    level: SupportLevel,
    mechanism: str | None,
    plugin_kinds: frozenset[str],
) -> None:
    entry = support(
        harness, headless=False, capability=Capability.PLUGIN_INJECTION
    )
    assert entry is not None
    assert entry.level is level
    assert entry.mechanism == mechanism
    assert entry.plugin_kinds == plugin_kinds
    if level is SupportLevel.DEGRADED:
        assert "MCP servers" in (entry.note or "")


@pytest.mark.parametrize(
    "capability", [Capability.PROACTIVE_SEND, Capability.TOOL_INJECTION]
)
def test_golden_codex_interactive_has_the_harness_mcp_surface(
    capability: Capability,
) -> None:
    # WP5-B: proven by tests/daemon/harnesses/codex/test_codex_interactive_mcp.py
    entry = support("codex", headless=False, capability=capability)
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "app_server"


def test_golden_codex_interactive_session_lifecycle_survives_daemon_restart() -> None:
    entry = support(
        "codex", headless=False, capability=Capability.SESSION_LIFECYCLE
    )
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "app_server"
    assert entry.note is not None
    assert "Linux verified" in entry.note
    assert "same thread" in entry.note
    assert "viewer detach/reconnect" in entry.note
    assert "macOS UNKNOWN" in entry.note
    assert "macOS PTY" in entry.note
    assert "Windows UNKNOWN" in entry.note
    assert "Windows console" in entry.note


@pytest.mark.parametrize(
    "capability", [Capability.PROACTIVE_SEND, Capability.TOOL_INJECTION]
)
def test_golden_codex_headless_worker_tools_are_native_app_server(
    capability: Capability,
) -> None:
    entry = support("codex", headless=True, capability=capability)
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "app_server"


def test_golden_cc_managed_pi_and_codex_can_coordinate() -> None:
    """Coordinator = attach-or-exec plus wake/send/tools, all native.

    Pi headless joined the coordinator-capable set when the RPC worker grew
    the mobe extension carrier (pi_mobe.ts), codex
    headless joined when CodexAppServerProcess wired the worker_channel
    through thread/start config overrides, and interactive pi joined when the
    attach carrier (pi_harness_attach.ts) plus the generalized daemon carrier
    protocol landed: managed pi and codex workers can now proactively send
    and use the injected harness_* toolset as their own canonical actor, and
    so can an attached interactive pi session.  Interactive codex joined with
    WP5-B (mobe MCP mounted on its app-server).
    """

    def can_coordinate(harness: str, headless: bool) -> bool:
        row = declare(harness, headless=headless)

        def native(capability: Capability) -> bool:
            entry = row.get(capability)
            return entry is not None and entry.level is SupportLevel.NATIVE

        anchor = native(Capability.INTERACTIVE_ATTACH) or native(
            Capability.HEADLESS_EXEC
        )
        return anchor and all(
            native(capability)
            for capability in (
                Capability.WAKE_PUSH,
                Capability.PROACTIVE_SEND,
                Capability.TOOL_INJECTION,
            )
        )

    coordinators = {
        (harness, headless)
        for harness, headless in EXPECTED_ROWS
        if can_coordinate(harness, headless)
    }
    assert coordinators == {
        ("claude", False),
        ("claude", True),
        ("pi", False),
        ("pi", True),
        ("codex", False),
        ("codex", True),
        ("agy", True),
    }
