"""No daemon test installs or starts the real terminal host by accident (#2853).

A restore starts the terminal host when it does not answer.  A test that closed its
stand-in host would therefore download the pinned hc into its home and leave that
process behind.  Here every default way to a real host fails: the installation, the
start and the restart.  A stand-in passed to ``PrivateCoreSupervisor`` still works.

A test that needs the real defaults asks for the fixture ``real_terminal_host``.
A daemon in a process of its own is outside of this guard.

The guard has a MonkeyPatch of its own.  Asking for the fixture ``monkeypatch`` here
would create it before every other fixture of a test, so what the test replaced would
be put back only after its daemon was closed.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from mobe.core.app.terminals import HcAcquisitionError
from mobe.core.app.terminals.supervisor import supervisor


@pytest.fixture
def real_terminal_host() -> None:
    """Named by a test that wants the real installation and start of hc."""


@pytest.fixture(autouse=True)
def _no_real_terminal_host(request) -> Iterator[None]:
    if "real_terminal_host" in request.fixturenames:
        yield
        return

    def no_installation(*_args, **_options):
        raise HcAcquisitionError("a daemon test must not install the real hc")

    def no_start(*_args, **_options):
        raise OSError("a daemon test must not start the real hc")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(supervisor, "ensure_pinned_hc_installed", no_installation)
        for name in ("_default_launcher", "_default_restart_runner"):
            patch.setattr(supervisor.PrivateCoreSupervisor, name, staticmethod(no_start))
        yield
