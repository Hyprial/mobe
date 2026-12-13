"""Isolated homes, a light assembly app and a recording proxy (step 4, Q2).

Decision record:
- The proxy relay and the proxy-environment cleanup are reused from the
  shell-side merge fixtures, so both sides route through the same loopback
  relay; nothing here imports the CLI-side OIDC client.
- ``AssemblyApp`` carries only the attributes the real onboarding assembly
  mixin reads, as in ``tests/daemon/application/test_onboarding_logout_assembly``.
- Ownerless homes live under the short test temp root because the bootstrap
  dispatcher binds a unix socket path inside them.
- The promoted install is driven with a recording stand-in for the serving
  gateway class: the assembly helper only constructs it and hands it on, and
  the constructor keyword ``transport`` is what the tests inspect.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mobe.core.app.application.onboarding import _OnboardingAssemblyMixin
from mobe.kernel import secure_private_directory
from tests.shell.login.oidc_merge.support import ForwardingProxy, clear_proxy_environment
from tests.support.runtime._tmp import mobe_test_tmp_root
from tests.support.runtime.environment import home_with_node_id

__all__ = [
    "AssemblyApp",
    "ForwardingProxy",
    "OwnerlessHome",
    "RecordingGateway",
    "clear_proxy_environment",
    "promoted_inputs",
    "seed_login",
]

ISSUER = "https://issuer.example.test"


class AssemblyApp(_OnboardingAssemblyMixin):
    """The attributes the real assembly mixin reads from its application."""

    def __init__(self, home: Path) -> None:
        self.mobe_home = home
        self.state_dir = home / "state"
        self.epoch = "serving-epoch-1"
        self.stop_requests: list[str] = []

    def _request_stop(self, source: str, signal_number: int | None = None) -> None:
        self.stop_requests.append(source)


def seed_login(home: Path) -> None:
    secure_private_directory(home, create=True, mode=0o700)
    (home / "settings.json").write_text(
        json.dumps(
            {
                "identityIssuer": ISSUER,
                "identityMode": "oidc",
                "owner": "alice",
                "userId": "subject-1",
                "username": "alice",
            }
        ),
        encoding="utf-8",
    )
    (home / "secrets").mkdir(exist_ok=True)
    (home / "secrets" / "login.json").write_text(
        json.dumps({"version": 1, "issuer": ISSUER, "refreshToken": "token-abc"}),
        encoding="utf-8",
    )


class OwnerlessHome:
    """A fresh ownerless home and state directory under a short temporary root."""

    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="tp", dir=mobe_test_tmp_root()))
        self.home = self.root / "home"
        self.state = self.home / "state"
        home_with_node_id(self.home)
        (self.home / "settings.json").write_text(json.dumps({"version": 1}), encoding="utf-8")

    @property
    def socket(self) -> Path:
        return self.state / "daemon.sock"

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


class RecordingGateway:
    """Stand-in for the serving gateway class that records its construction."""

    constructed: list[dict[str, Any]] = []

    def __init__(self, **kwargs: Any) -> None:
        RecordingGateway.constructed.append(kwargs)
        self._transport = kwargs.get("transport")

    def migrate_generation(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def promoted_inputs(home: Path) -> tuple[Any, Any, Any]:
    """A runtime, an application and a context the promoted install accepts."""

    secure_private_directory(home, create=True, mode=0o700)

    runtime = SimpleNamespace(
        operation_service=None,
        home=home,
        state_dir=home / "state",
        claimed_operation_id="operation-1",
        adopt_promoted_surface=lambda _surface: None,
    )
    installed: list[Any] = []
    application = SimpleNamespace(
        install_onboarding=installed.append,
        _request_stop=lambda *_args: None,
        installed=installed,
    )
    context = SimpleNamespace(
        surface=SimpleNamespace(
            home_binding=str(home),
            host_control_session_id="host-control-1",
            view_session_id="view-1",
        ),
        owner="alice",
    )
    return runtime, application, context
