"""Static composition root for post-turn session plugins."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from mobe.core.app.composition import build_model_gateway
from mobe.kernel import parse_agent_uri

from .config import SessionPluginConfigReader
from .contracts import ConversationBlockPort, RecapGenerator, SessionPlugin
from .generation import GatewayRecapGenerator
from .host import SESSION_PLUGIN_EVENTS, SessionPluginHost
from .recap import RecapPlugin

SESSION_PLUGIN_CONSUMER_NAME = "session-plugins"


def _resolve_app_agent_model(app: Any, agent_id: str) -> str | None:
    parsed = parse_agent_uri(agent_id)
    target = parsed[2] if parsed is not None else agent_id
    desired = getattr(app, "desired_state", None)
    if desired is not None:
        try:
            for spec in desired.load().harnesses:
                if getattr(spec, "name", None) == target:
                    model = getattr(spec, "model", None)
                    if isinstance(model, str) and model.strip():
                        return model.strip()
        except Exception:
            pass
    getter = getattr(getattr(app, "agents", None), "get", None)
    record = getter(target) if callable(getter) else None
    model = getattr(record, "model", None) if record is not None else None
    return model.strip() if isinstance(model, str) and model.strip() else None


def build_default_plugins(
    *, model_gateway: Any = None, resolve_agent_model: Callable[[str], str | None] | None = None,
    recap_generator: RecapGenerator | None = None,
) -> tuple[SessionPlugin, ...]:
    generator = recap_generator or (
        GatewayRecapGenerator(model_gateway=model_gateway, resolve_agent_model=resolve_agent_model)
        if model_gateway is not None
        else None
    )
    return (RecapPlugin(generator=generator),) if generator is not None else ()


def wire_session_plugins(
    *, daemon_hooks: Any, inbox: Any, mobe_home: Path,
    conversation_port: ConversationBlockPort | None = None,
    model_gateway: Any = None, resolve_agent_model: Callable[[str], str | None] | None = None,
    recap_generator: RecapGenerator | None = None,
    plugins: Sequence[SessionPlugin] | None = None, logger: Callable[..., None] | None = None,
) -> SessionPluginHost:
    registered = tuple(plugins) if plugins is not None else build_default_plugins(
        model_gateway=model_gateway, resolve_agent_model=resolve_agent_model, recap_generator=recap_generator,
    )
    host = SessionPluginHost(
        plugins=registered, conversation_port=conversation_port,
        config_reader=SessionPluginConfigReader(mobe_home), inbox=inbox, logger=logger,
    )
    daemon_hooks.register_consumer(SESSION_PLUGIN_CONSUMER_NAME, host, SESSION_PLUGIN_EVENTS)
    return host


def wire_app_session_plugins(app: Any, *, daemon_hooks: Any, inbox: Any) -> SessionPluginHost:
    model_gateway = getattr(app, "_model_gateway", None)
    if model_gateway is None and getattr(app, "state_dir", None) is not None:
        model_gateway = build_model_gateway(app.state_dir)
    return wire_session_plugins(
        daemon_hooks=daemon_hooks, inbox=inbox, mobe_home=app.mobe_home,
        conversation_port=getattr(app, "_session_conversation_port", None),
        model_gateway=model_gateway,
        resolve_agent_model=lambda actor: _resolve_app_agent_model(app, actor),
        recap_generator=getattr(app, "_recap_generator", None),
        logger=getattr(app, "_log", None),
    )


def close_app_session_plugins(app: Any, *, timeout: float) -> None:
    host = getattr(app, "_session_plugins", None)
    if host is None:
        return
    app._session_plugins = None
    if not host.close(timeout):
        raise RuntimeError("session plugin host did not drain")


__all__ = [
    "SESSION_PLUGIN_CONSUMER_NAME", "build_default_plugins",
    "close_app_session_plugins", "wire_app_session_plugins", "wire_session_plugins",
]
