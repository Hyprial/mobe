"""Mobile-expose v1 wire operations mixin for the forwarding sidecar controller."""

from __future__ import annotations

import re

from ..policy import FORWARD_PROTOCOL_VERSION, ForwardingSidecarError


class MobileExposeMixin:
    """Protocol-v8 ``mobile-expose`` / ``mobile-unexpose`` controller operations."""

    _mobile_expose_capable: bool
    _mobile_exposed_port: int | None
    _mobile_exposed_target: str | None

    @property
    def mobile_expose_capable(self) -> bool:
        return self._mobile_expose_capable

    @property
    def mobile_exposed_port(self) -> int | None:
        return self._mobile_exposed_port

    def _require_mobile_expose_capability(self) -> None:
        if not self._mobile_expose_capable:
            raise ForwardingSidecarError(
                "SIDECAR_EXPOSE_UNSUPPORTED: forwarding sidecar does not advertise "
                "the required mobile-expose-v1 and mobile-local-v1 capabilities",
                code="SIDECAR_EXPOSE_UNSUPPORTED",
            )

    def mobile_expose(self, port: int, target: str) -> dict[str, object]:
        """Expose a private mobile IPC endpoint over PROXY v2 on a Tailcat port."""

        self._require_mobile_expose_capability()
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ForwardingSidecarError(
                "BAD_REQUEST: mobile port must be between 1024 and 65535",
                code="BAD_REQUEST",
            )
        if not isinstance(target, str) or not re.fullmatch(r"local:[0-9a-f]{32}", target):
            raise ForwardingSidecarError(
                "BAD_REQUEST: invalid mobile IPC target",
                code="BAD_REQUEST",
            )
        event = self._request(
            {
                "v": FORWARD_PROTOCOL_VERSION,
                "op": "mobile-expose",
                "port": port,
                "target": target,
            },
            "mobile-exposed",
        )
        if (
            event.get("port") != port
            or event.get("target") != target
            or event.get("proxyProtocol") != "v2"
        ):
            raise ForwardingSidecarError(
                "mobile-exposed event does not match request", code="FORWARD_PROTOCOL", cause="invalid-reply",
            )
        self._mobile_exposed_port = port
        self._mobile_exposed_target = target
        return {"port": port, "target": target, "proxyProtocol": "v2"}

    def mobile_unexpose(self, port: int) -> None:
        """Close an active mobile-expose Tailcat listener and its streams."""

        self._require_mobile_expose_capability()
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ForwardingSidecarError(
                "BAD_REQUEST: mobile port must be between 1024 and 65535",
                code="BAD_REQUEST",
            )
        event = self._request(
            {
                "v": FORWARD_PROTOCOL_VERSION,
                "op": "mobile-unexpose",
                "port": port,
            },
            "mobile-unexposed",
        )
        if event.get("port") != port:
            raise ForwardingSidecarError(
                "mobile-unexposed event does not match request",
                code="FORWARD_PROTOCOL", cause="invalid-reply",
            )
        if self._mobile_exposed_port == port:
            self._mobile_exposed_port = None
            self._mobile_exposed_target = None
