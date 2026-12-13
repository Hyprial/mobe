"""Static composition root for post-turn session plugins."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Any

from .config import SessionPluginConfigReader
from .contracts import ConversationBlockPort, RecapGenerator, SessionPlugin
from .generation import GatewayRecapGenerator
from .host import SESSION_PLUGIN_EVENTS, SessionPluginHost
from .recap import RecapPlugin

SESSION_PLUGIN_CONSUMER_NAME = "session-plugins"


def build_default_plugins(*, recap_generator: RecapGenerator | None = None) -> tuple[SessionPlugin, ...]:
    return (RecapPlugin(generator=recap_generator),) if recap_generator else ()


def wire_session_plugins(
    *, daemon_hooks: Any, inbox: Any, mobe_home: Path,
    conversation_port: ConversationBlockPort | None = None,
    recap_generator: RecapGenerator | None = None,
    plugins: Sequence[SessionPlugin] | None = None, logger: Callable[..., None] | None = None,
) -> SessionPluginHost:
    registered = tuple(plugins) if plugins is not None else build_default_plugins(
        recap_generator=recap_generator,
    )
    host = SessionPluginHost(
        plugins=registered, conversation_port=conversation_port,
        config_reader=SessionPluginConfigReader(mobe_home), inbox=inbox, logger=logger,
    )
    daemon_hooks.register_consumer(SESSION_PLUGIN_CONSUMER_NAME, host, SESSION_PLUGIN_EVENTS)
    return host


def wire_app_session_plugins(app: Any, *, daemon_hooks: Any, inbox: Any) -> SessionPluginHost:
    from mobe.core.app.application.model_binding import session_models

    generator = getattr(app, "_recap_generator", None) or GatewayRecapGenerator(partial(session_models, app))
    return wire_session_plugins(
        daemon_hooks=daemon_hooks, inbox=inbox, mobe_home=app.mobe_home,
        conversation_port=getattr(app, "_session_conversation_port", None),
        recap_generator=generator,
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
