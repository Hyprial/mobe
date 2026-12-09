"""Private decision-model launch envelope shared by the packaged worker and its parent."""

import re
import ipaddress
import json
from dataclasses import dataclass, field
from urllib.parse import urlsplit

LAUNCH_ENV = "MOBE_JEV_LAUNCH"


@dataclass(frozen=True, slots=True)
class WorkerBinding:
    model: str
    url: str = field(repr=False)
    key: str = field(repr=False)

    def __post_init__(self) -> None:
        try:
            endpoint = urlsplit(self.url)
            loopback = ipaddress.ip_address(endpoint.hostname).is_loopback
            valid = endpoint.scheme == "http" and loopback and endpoint.port
        except (TypeError, ValueError):
            valid = False
        if not valid or any((endpoint.username is not None, endpoint.password is not None,
                             endpoint.path, endpoint.query, endpoint.fragment)):
            raise ValueError("invalid decision endpoint")
        if not isinstance(self.key, str) or not self.key or not isinstance(self.model, str):
            raise ValueError("invalid decision model binding")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", self.model) or self.model.startswith("group/"):
            raise ValueError("invalid decision model binding")

    @classmethod
    def decode(cls, raw: str | None) -> "WorkerBinding":
        try:
            data = json.loads(raw)
            if not isinstance(data, dict) or set(data) != {"model", "url", "key"}:
                raise ValueError
            return cls(data["model"], data["url"], data["key"])
        except (TypeError, ValueError, AttributeError, RecursionError):
            raise ValueError("a bound decision model is required") from None

    def encode(self) -> str:
        return json.dumps({"model": self.model, "url": self.url, "key": self.key})

    def select(self, requested: str | None) -> str:
        if requested is None:
            return self.model
        instance, _, _ = self.model.partition("/")
        candidate = requested if "/" in requested else f"{instance}/{requested}"
        prefix, _, name = candidate.partition("/")
        if prefix == instance and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
            return candidate
        raise ValueError("model is outside the bound decision model set")

    def effective_config(self, concurrency: int, version: int) -> dict[str, object]:
        return {
            "concurrency": concurrency, "mode": "pool", "model": self.model,
            "protocolVersion": version, "modelInstance": self.model.partition("/")[0],
        }
