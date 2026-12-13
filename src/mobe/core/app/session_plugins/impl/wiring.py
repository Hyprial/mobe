"""Static composition root for post-turn session plugins."""

from __future__ import annotations

from collections.abc import Sequence
from functools import partial
from typing import Any

from mobe.core.domain.messaging.interface import TurnRouteReader

from .config import SessionPluginConfigReader
from .contracts import ConversationBlockPort, RecapGenerator, SessionPlugin
from .generation import GatewayRecapGenerator
from .host import SESSION_PLUGIN_EVENTS, SessionPluginHost
from .recap import RecapPlugin

SESSION_PLUGIN_CONSUMER_NAME = "session-plugins"


def wire_app_session_plugins(
    app: Any, *, daemon_hooks: Any, inbox: TurnRouteReader, conversation_port: ConversationBlockPort | None,
    recap_generator: RecapGenerator | None, plugins: Sequence[SessionPlugin] | None,
) -> None:
    from mobe.core.app.application.model_binding import session_models

    if app._session_plugins is not None:
        raise RuntimeError("session plugins already wired")
    if plugins is None:
        generator = recap_generator or GatewayRecapGenerator(partial(session_models, app))
        plugins = (RecapPlugin(generator=generator),)
    host = SessionPluginHost(
        plugins=plugins, conversation_port=conversation_port, inbox=inbox,
        config_reader=SessionPluginConfigReader(app.mobe_home), logger=app._log,
    )
    try:
        daemon_hooks.register_consumer(SESSION_PLUGIN_CONSUMER_NAME, host, SESSION_PLUGIN_EVENTS)
    except Exception:
        host.close(0)
        raise
    app._session_plugins = host


def close_app_session_plugins(host: SessionPluginHost, *, timeout: float) -> None:
    if not host.close(timeout):
        raise RuntimeError("session plugin host did not drain")
