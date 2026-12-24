"""Isolated Node launches and a recording Pi daemon endpoint for tests."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mobe.core.edge.adapters.harness.pi.loader import PiStartPreconditionError, find_pi_package_root
from mobe.kernel import listen_local_ipc, native_profile_environment

PI_RPC_DRIVER = Path(__file__).resolve().parents[5] / "tests/fixtures/harnesses/pi_rpc_driver.mjs"


def sdk_root(*, required=True):
    override = os.environ.get("MOBE_TEST_PI_PACKAGE_ROOT")
    if override is not None:
        root = Path(override)
        try:
            manifest = json.loads((root / "package.json").read_text(encoding="utf-8")) if root.is_absolute() else None
        except (OSError, ValueError):
            manifest = None
        if (
            isinstance(manifest, dict)
            and manifest.get("name") == "@earendil-works/pi-coding-agent"
            and (root / "dist" / "index.js").is_file()
        ):
            return root.resolve()
        raise RuntimeError("MOBE_TEST_PI_PACKAGE_ROOT must name an installed Pi SDK package")
    try:
        return find_pi_package_root(("pi",), os.environ)
    except (PiStartPreconditionError, OSError) as error:
        if required:
            raise RuntimeError("the real Pi SDK is required") from error
        return None


def node_environment(home: Path, overrides: dict[str, str] | None = None) -> dict[str, str]:
    profile, _ = native_profile_environment(home, os.environ)
    environment = {"PATH": os.environ.get("PATH", ""), "HOME": str(home), **profile}
    if "SYSTEMROOT" in os.environ:
        environment["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    environment.update(overrides or {})
    return environment


class RecordingDaemon:
    """Serve one newline-delimited JSON request per local IPC connection."""

    def __init__(self, endpoint: Path, respond: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        self.frames: list[dict[str, Any]] = []
        self._respond = respond
        self._stopping = threading.Event()
        self._server = listen_local_ipc(endpoint, backlog=4)
        self._server.settimeout(0.1)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stopping.is_set():
            try:
                connection, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                if self._stopping.is_set():
                    return
                raise
            with connection:
                line = bytearray()
                while b"\n" not in line:
                    chunk = connection.recv(64 * 1024)
                    if not chunk:
                        break
                    line.extend(chunk)
                if not line.strip():
                    continue
                frame = json.loads(line.partition(b"\n")[0])
                self.frames.append(frame)
                answer = self._respond(frame)
                connection.sendall(json.dumps(answer, separators=(",", ":")).encode() + b"\n")

    def close(self) -> None:
        """Stop serving while the caller still owns the temporary endpoint directory."""
        if not self._stopping.is_set():
            self._stopping.set()
            self._server.close()
        self._thread.join(timeout=1)
        assert not self._thread.is_alive(), "fake daemon listener did not stop"
