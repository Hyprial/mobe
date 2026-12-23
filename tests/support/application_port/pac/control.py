"""Typed fake base for PAC control dispatch tests."""

from typing import Any


class FakePacControlPort:
    def dispatch_pac_write(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("dispatch_pac_write")

    def preview_pac_gc(self) -> dict[str, Any]:
        raise NotImplementedError("preview_pac_gc")
