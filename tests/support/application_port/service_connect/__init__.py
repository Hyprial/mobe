"""Typed fake base for ServiceConnectPort dispatch tests."""


class FakeServiceConnectPort:
    def dispatch_service_connect(
        self, method: str, params: dict[str, object]
    ) -> dict[str, object]:
        raise NotImplementedError("dispatch_service_connect")

    def dispatch_service_grants(
        self, method: str, params: dict[str, object]
    ) -> dict[str, object]:
        raise NotImplementedError("dispatch_service_grants")
