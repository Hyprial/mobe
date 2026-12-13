"""Isolate fake sidecar launches from the host's proxy settings."""

from pathlib import Path

from mobe.core.app.configuration.daemon_proxy import DaemonProxy
from mobe.kernel import secure_private_directory


def direct_sidecar_home(tmp_path: Path) -> Path:
    home = secure_private_directory(tmp_path / "home", create=True, mode=0o700)
    DaemonProxy.for_home(home).set(expected_revision=0, mode="off", no_proxy=[])
    return home
