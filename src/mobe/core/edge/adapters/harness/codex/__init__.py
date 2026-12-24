"""Codex harness facade (semantic re-export root).

Names load on first use (2026-12-25, #2465): a Codex member in a terminal needs
only ``interface`` and ``launch``, and must not load the app-server client.
"""

__all__ = [
    "APP_SERVER_STARTUP_MARGIN_SECONDS",
    "APP_SERVER_STARTUP_TIMEOUT_SECONDS_DEFAULT",
    "THREAD_START_TIMEOUT_SECONDS_DEFAULT",
    "CodexInteractiveAppServer",
    "CodexInteractiveResumeError",
    "CodexInteractiveResumePending",
    "interactive_channel_config_args",
    "MANAGED_TURN_IDLE_TIMEOUT_SECONDS",
    "CodexInteractiveCarrier",
    "CodexInteractiveTurnClient",
    "CodexAppServerClient",
    "CodexAppServerProcess",
    "MOBE_MCP_SERVER_NAME",
    "CodexLaunchInputs",
    "build_codex_launch_inputs",
    "_git_metadata_roots",
    "_sandbox_writable_roots_config",
    "_server_request_response",
    "_thread_config",
    "_validate_codex_native_load",
    "_worker_channel_config",
    "CodexAgentHomeError",
    "CodexNativeLoadEvidence",
    "prepare_codex_runtime_context",
    "prepare_codex_runtime_roots",
    "resolve_codex_p2_resume_model",
    "PROCESS_FORCE_JOIN_SECONDS",
    "REQUEST_TIMEOUT_SECONDS_DEFAULT",
    "CodexAppServerRpcError",
    "_OwnedProcessGroup",
    "_darwin_group_has_live_members",
    "_linux_group_has_live_members",
    "_managed_process_group",
    "_parse_linux_process_stat",
    "_process_birth_identity",
    "_spawn_managed_codex",
    "PROCESS_FORCE_KILL_SECONDS",
]


def __getattr__(name: str):
    if name not in __all__:
        raise AttributeError(name)
    from . import app_server, carrier, client, launch, native_env, process, projection

    for module in (process, projection, launch, native_env, app_server, carrier, client):
        if name in vars(module):
            globals()[name] = value = getattr(module, name)
            return value
    raise AttributeError(name)
