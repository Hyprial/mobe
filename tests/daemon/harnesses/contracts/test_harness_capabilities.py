"""Capability declaration table tests (design §2.4).

The table is the single source of truth for what each harness
can do.  These tests lock tonight's honest baseline: unlocking a capability
later requires changing the table and these assertions in the same PR.
"""

from __future__ import annotations

import importlib

import pytest

from mobe.core.runtime.harness.capabilities import (
    WHOLE_SESSION_SOURCES,
    CapabilitySupport,
    declare,
    support,
)

from mobe.kernel import SupportLevel

from mobe.kernel import Capability

EXPECTED_ROWS = {"claude", "pi", "codex", "jev", "agy"}

KNOWN_MECHANISMS = frozenset(
    {
        "channel",
        "app_server",
        "extension",
        "python_worker",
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
    "app_server": [
        ("mobe.core.edge.adapters.harness.codex.interface", "prepare_codex_terminals"),
    ],
    "extension": [
        ("mobe.core.edge.adapters.harness.pi.interface", "prepare_pi_terminal"),
        ("mobe.core.edge.adapters.harness.pi", "PI_TERMINAL_EXTENSION"),
    ],
    "python_worker": [("mobe.core.edge.adapters.harness.python_worker", "PythonHarnessProcess")],
    "launch_args": [
        ("mobe.core.edge.adapters.harness.claude.terminal", "prepare_claude_terminal"),
        ("mobe.core.edge.adapters.harness.agy.interface", "prepare_agy_terminal"),
        ("mobe.core.edge.adapters.harness.pi.interface", "prepare_pi_terminal"),
    ],
}


def test_only_jev_runs_without_a_terminal() -> None:
    assert {harness for harness in EXPECTED_ROWS if Capability.HEADLESS_EXEC in declare(harness)} == {"jev"}


def test_rows_are_complete_and_well_formed() -> None:
    for harness in EXPECTED_ROWS:
        row = declare(harness)
        assert row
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
        for harness in EXPECTED_ROWS
        for entry in declare(harness).values()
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
        declare("lark")
    with pytest.raises(KeyError):
        declare("user-proxy")


def test_jev_declares_a_bounded_python_worker() -> None:
    from mobe.core.runtime.harness.capabilities import HarnessConcurrency, concurrency

    jev = support("jev", capability=Capability.HEADLESS_EXEC)
    assert jev is not None and jev.level is SupportLevel.NATIVE
    assert jev.mechanism == "python_worker"
    assert concurrency("jev") == HarnessConcurrency("pool", 10)


# --- Golden baseline assertions (change table + tests together to unlock) ---


def test_golden_cc_interactive_attach_is_channel() -> None:
    entry = support("claude", capability=Capability.INTERACTIVE_ATTACH)
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "channel"


@pytest.mark.parametrize(
    "capability",
    [
        Capability.PROACTIVE_SEND,
        Capability.TOOL_INJECTION,
    ],
)
def test_golden_pi_interactive_attach_capabilities_are_extension(
    capability: Capability,
) -> None:
    """Pi terminal startup supplies its tool extension and session arguments."""

    entry = support("pi", capability=capability)
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "extension"


@pytest.mark.parametrize("capability", [
    Capability.INTERACTIVE_ATTACH, Capability.SESSION_LIFECYCLE, Capability.MODEL_SELECT,
])
def test_pi_terminal_lifecycle_uses_launch_arguments(capability: Capability) -> None:
    entry = support("pi", capability=capability)
    assert entry is not None
    assert (entry.level, entry.mechanism) == (SupportLevel.NATIVE, "launch_args")


def test_pi_uses_a_host_notice_and_explicit_reads() -> None:
    entry = support("pi", capability=Capability.WAKE_PUSH)
    assert entry is not None
    assert (entry.level, entry.mechanism) == (SupportLevel.UNSUPPORTED, None)
    assert entry.note is not None
    assert "terminal host" in entry.note
    assert "harness_read" in entry.note


def test_historical_pi_carrier_source_does_not_imply_whole_session_coverage() -> None:
    from mobe.kernel import SESSION_CARRIER_SOURCES

    assert "pi-extension" in SESSION_CARRIER_SOURCES
    assert WHOLE_SESSION_SOURCES == {"claude-channel"}


def test_golden_cc_interactive_permission_set_is_launch_args() -> None:
    """S9 item G (ruling R15): the member's cell policy reaches the Claude TUI
    as launch settings. There is no acknowledgement handshake, "allow" means
    the TUI stops asking rather than a ceiling, and a policy change restarts
    the TUI, so the entry is degraded and names those costs."""

    entry = support("claude", capability=Capability.PERMISSION_SET)
    assert entry is not None
    assert entry.level is SupportLevel.DEGRADED
    assert entry.mechanism == "launch_args"
    assert entry.note is not None
    for cost in ("acknowledgement", "stops asking", "restarts"):
        assert cost in entry.note


def test_golden_codex_interactive_attach_is_app_server() -> None:
    entry = support("codex", capability=Capability.INTERACTIVE_ATTACH)
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "app_server"


def test_agy_attaches_through_its_launch_and_says_when_a_conversation_is_lost() -> None:
    attach = support("agy", capability=Capability.INTERACTIVE_ATTACH)
    session = support("agy", capability=Capability.SESSION_LIFECYCLE)
    assert attach is not None and (attach.level, attach.mechanism) == (SupportLevel.NATIVE, "launch_args")
    assert session is not None and session.level is SupportLevel.DEGRADED


def test_golden_codex_interactive_wake_push_is_app_server() -> None:
    entry = support("codex", capability=Capability.WAKE_PUSH)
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
        harness, capability=Capability.PLUGIN_INJECTION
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
    entry = support("codex", capability=capability)
    assert entry is not None
    assert entry.level is SupportLevel.NATIVE
    assert entry.mechanism == "app_server"


def test_golden_codex_interactive_session_lifecycle_survives_daemon_restart() -> None:
    entry = support("codex", capability=Capability.SESSION_LIFECYCLE)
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


def test_golden_claude_and_codex_declare_native_coordination() -> None:
    """Coordinator = attach plus wake/send/tools, all native."""

    def can_coordinate(harness: str) -> bool:
        row = declare(harness)

        def native(capability: Capability) -> bool:
            entry = row.get(capability)
            return entry is not None and entry.level is SupportLevel.NATIVE

        return native(Capability.INTERACTIVE_ATTACH) and all(
            native(capability)
            for capability in (
                Capability.WAKE_PUSH,
                Capability.PROACTIVE_SEND,
                Capability.TOOL_INJECTION,
            )
        )

    assert {harness for harness in EXPECTED_ROWS if can_coordinate(harness)} == {"claude", "codex"}
