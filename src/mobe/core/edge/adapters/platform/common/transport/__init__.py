"""Internal transport implementations; value types live in runtime.ports."""

from .effects import HttpxTransportEffects
from .http import classify_httpx_exception, execute_http_effect
from .lifecycle import TransportResourceOwner
from .media import SCHEMA_VERSION, SealedNativeMediaAuthority
from .websocket import WebSocketOpenError, observe_connection_closed, open_websocket_once

__all__ = [
    "HttpxTransportEffects",
    "SCHEMA_VERSION",
    "SealedNativeMediaAuthority",
    "TransportResourceOwner",
    "WebSocketOpenError",
    "classify_httpx_exception",
    "execute_http_effect",
    "observe_connection_closed",
    "open_websocket_once",
]
