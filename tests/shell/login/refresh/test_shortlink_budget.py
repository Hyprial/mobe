"""KP-271 (b): the short-link display budget no longer cuts the refresh short.

The production numbers are a 3 s display budget and a token endpoint that
answers after 6 s; the tests keep the same ratio at 0.5 s and 1.0 s.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from mobe.core.app.invites.shortlink import ShortLinkUnavailable, shorten_invite_link

from .support import FIRST_REFRESH, RotatingIssuer, env_for, local_refresh, seed_home

LINK = "https://invite.mobe.invalid/join#v1.secret"
_REPO = Path(__file__).resolve().parents[4]


def _use_issuer(monkeypatch: pytest.MonkeyPatch, issuer: RotatingIssuer) -> None:
    import mobe.daemon

    monkeypatch.setattr(
        mobe.daemon, "resolve_profile", lambda **_kw: (issuer.profile(), "test")
    )


def test_slow_token_answer_is_still_saved_after_the_short_link_gives_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_delay = 1.0
        _use_issuer(monkeypatch, issuer)

        with pytest.raises(ShortLinkUnavailable, match="SHORT_LINK_TIMEOUT"):
            shorten_invite_link(
                LINK,
                home=home,
                environ=env_for(home),
                endpoint="http://127.0.0.1:9/j",
                timeout=0.5,
            )
        deadline = time.monotonic() + 5.0
        while local_refresh(home) == FIRST_REFRESH and time.monotonic() < deadline:
            time.sleep(0.05)

        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == issuer.current == "rt-1"


def test_invite_command_waits_for_the_refresh_before_the_process_exits(
    tmp_path: Path,
) -> None:
    """A real CLI process: the invite prints the long link, then exit waits."""

    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_delay = 1.0
        script = textwrap.dedent(
            f"""
            import functools, sys
            import mobe.daemon
            from mobe.core.app.configuration.network_profile import NetworkProfile
            from mobe.core.app.invites import shortlink
            from mobe.cli.commands.common import support as cli_support
            from mobe.cli.runtime import entry as cli
            from tests.shell.cli.org.test_cli_org import _invite_result

            profile = NetworkProfile(org="acme", issuer={issuer.issuer!r}, client_id="mobe")
            mobe.daemon.resolve_profile = lambda **_kw: (profile, "test")
            cli_support._daemon_request = lambda *_a, **_k: _invite_result()
            shortlink.shorten_invite_link = functools.partial(
                shortlink.shorten_invite_link, timeout=0.5
            )
            sys.argv = ["mobe", "org", "invite", "group-acme", "--user", "bob", "--json"]
            try:
                cli.app()
            except SystemExit as stop:
                sys.exit(stop.code)
            """
        )
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path),
            "MOBE_HOME": str(home),
            "MOBE_OWNER": "",
            "HARNESS_STATE_DIR": str(tmp_path / "state"),
            "MOBE_SHORTLINK_ENDPOINT": "http://127.0.0.1:9/j",
            "PYTHONPATH": f"{_REPO}{':' + str(_REPO / 'src')}",
        }
        done = subprocess.run(
            [sys.executable, "-c", script],
            cwd=_REPO,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

        assert done.returncode == 0, done.stderr
        payload = json.loads(done.stdout)
        assert payload["short"] is None
        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == issuer.current == "rt-1"
