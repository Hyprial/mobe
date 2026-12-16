"""Run the isolated daemon with a sidecar stand-in and no external forwarding."""

from unittest.mock import patch

from mobe.cli import main
from mobe.core.app.application import DaemonApplication


class _Supervisor:
    def expose(self, exposure, *, admission, keys):
        assert admission == "keys" and not keys
        return dict(exposure)

    def ensure_exposure(self, exposure):
        return None

    def close(self):
        pass


def _start(app):
    if app._forwarding_supervisor is None:
        app._forwarding_supervisor = _Supervisor()


if __name__ == "__main__":
    with patch.object(DaemonApplication, "_start_forwarding_supervisor", _start):
        main()
