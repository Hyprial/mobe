# Decision record (W1E-2, 2026-11-21):
# - ExposureStore writes inside the guarded daemon state directory via
#   tempfile.mkstemp + os.replace instead of temporary.chmod(0o600).
"""The durable network exposure store."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .policy import (
    ForwardingSidecarError,
    normalize_exposure_record,
)


@dataclass
class _Snapshot:
    active: dict[int, dict[str, object]] = field(default_factory=dict)
    accepted: list[dict[str, object]] = field(default_factory=list)
    rejected: list[dict[str, object]] = field(default_factory=list)

    def replacing(self, port: int, replacement: dict[str, object] | None) -> list[object]:
        """Keep unrelated records verbatim, including duplicates and unrecognized ports."""
        records = [item for item in self.accepted if item["port"] != port]
        if replacement is not None:
            records.append(replacement)
        records.sort(key=lambda item: item["port"])
        result: list[object] = list(records)
        for row in self.rejected:
            item = row["exposure"]
            value = item.get("port") if isinstance(item, dict) else None
            if type(value) is not int or value != port:
                result.append(item)
        return result


class ExposureStore:
    """Small atomic desired-state file owned by the daemon state directory."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()

    def _read(self) -> _Snapshot:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return _Snapshot()
        except (OSError, ValueError) as error:
            raise ForwardingSidecarError(
                f"cannot read desired network exposures: {self._path}",
                code="FORWARD_PROTOCOL", cause="invalid-record",
            ) from error
        if not isinstance(raw, dict) or raw.get("version") != 1:
            raise ForwardingSidecarError(
                "desired network exposures have an unsupported format",
                code="FORWARD_PROTOCOL", cause="invalid-record",
            )
        items = raw.get("exposures")
        if not isinstance(items, list):
            raise ForwardingSidecarError(
                "desired network exposures must be an array", code="FORWARD_PROTOCOL", cause="invalid-record",
            )
        snapshot = _Snapshot()
        for item in items:
            # One entry that no longer validates (e.g. v2 on a tcp target,
            # written before that was refused) must not take down forwarding:
            # skip it and keep it visible instead.
            try:
                if not isinstance(item, dict):
                    raise ForwardingSidecarError(
                        "desired network exposure must be an object",
                        code="FORWARD_PROTOCOL", cause="invalid-record",
                    )
                if isinstance(item.get("proxyProtocol"), (list, dict)):
                    raise ForwardingSidecarError(
                        "proxy protocol must be v2 or none", code="FORWARD_PROTOCOL", cause="invalid-record",
                    )
                normalized = normalize_exposure_record(item)
            except ForwardingSidecarError as error:
                snapshot.rejected.append({"exposure": item, "reason": str(error)})
                continue
            snapshot.active[int(normalized["port"])] = normalized
            snapshot.accepted.append(item)
        return snapshot

    def rejected(self) -> list[dict[str, object]]:
        """Persisted entries skipped by the last read, with their reasons."""

        with self._lock:
            return self._read().rejected

    def _write(self, exposures: list[object]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        payload = {
            "version": 1,
            "exposures": exposures,
        }
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{self._path.name}.", suffix=".tmp", dir=self._path.parent
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(
                    json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n"
                )
            os.replace(temporary, self._path)
        finally:
            temporary.unlink(missing_ok=True)

    def list(self) -> list[dict[str, object]]:
        with self._lock:
            return list(self._read().active.values())

    def set(self, exposure: Mapping[str, object]) -> dict[str, object]:
        normalized = normalize_exposure_record(exposure)
        with self._lock:
            snapshot = self._read()
            port = int(normalized["port"])
            existing = snapshot.active.get(port)
            if existing is not None and existing != normalized:
                raise ForwardingSidecarError(
                    f"port {port} is already exposed; unexpose it before changing the target",
                    code="FORWARD_PROTOCOL", cause="conflict",
                )
            self._write(snapshot.replacing(port, normalized))
        return normalized

    def remove(self, port: int) -> bool:
        with self._lock:
            snapshot = self._read()
            if port not in snapshot.active:
                return False
            self._write(snapshot.replacing(port, None))
            return True
