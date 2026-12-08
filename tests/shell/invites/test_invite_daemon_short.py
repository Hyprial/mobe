"""``mobe org invite`` only relays the daemon's short link (step 5 L1, KP-275).

Decisions recorded here instead of inline:

* Ruling (B)/B1 (t1rd 2026-12-08): the daemon answers ``org.invite`` with
  ``short`` and ``shortLinkReason``; the CLI passes both through untouched,
  never shortens a link itself, never reads ``secrets/login.json`` and sends
  no HTTP.  stderr gets the ``org.invite.short_link_unavailable`` progress
  with the daemon's code whenever the reason is set, with no special case:
  t257 ruling 1 (2026-12-08) keeps the former CLI's notice for
  ``SHORT_LINK_NOT_LOGGED_IN`` because step 5 is a migration and does not
  change what the user sees; the plan's "stays silent" contradicted the code.
* The tripwire runs a real CLI process so ``sys.modules`` is not shared with
  other tests.  The home holds a valid login for a loopback issuer, the
  profile resolver points there and ``MOBE_SHORTLINK_ENDPOINT`` points at a
  loopback ``/j``, so today's CLI really imports the login flow, opens the
  credential and sends.  An audit hook records ``open`` of ``login.json`` and
  every ``socket.connect`` to an address tuple; ``flow_before`` checks the
  harness itself did not import the flow before the command ran.
* The daemon's ``short`` differs from the loopback ``/j`` answer, so a CLI
  that still shortens cannot pass the passthrough checks by accident.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

from typer.testing import CliRunner

from mobe.cli.commands.common import support as _cli_support
from mobe.cli.runtime import entry as cli
from tests.daemon.identity.invite_short_link.support import JServer, MintingIssuer, seed_home
from tests.shell.cli.org.test_cli_org import _invite_result, _org_ipc_env

_REPO = Path(__file__).resolve().parents[3]
_COMMANDS = _REPO / "src" / "mobe" / "cli" / "commands" / "org" / "member" / "commands.py"
DAEMON_SHORT = "https://short.example.test/s/from-daemon"
UNREACHABLE_ENDPOINT = "http://127.0.0.1:9/j"


def _daemon_result(short: str | None, reason: str | None) -> dict[str, object]:
    return {**_invite_result(), "short": short, "shortLinkReason": reason}


def _invoke(monkeypatch, tmp_path: Path, result: dict[str, object], *, json_output: bool = True):
    _org_ipc_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MOBE_SHORTLINK_ENDPOINT", UNREACHABLE_ENDPOINT)
    monkeypatch.setattr(_cli_support, "_daemon_request", lambda *_a, **_k: dict(result))
    argv = ["org", "invite", "group-acme", "--user", "bob"] + (["--json"] if json_output else [])
    return CliRunner().invoke(cli.app, argv)


def test_the_invite_command_no_longer_imports_the_cli_short_link_module() -> None:
    source = _COMMANDS.read_text(encoding="utf-8")

    assert "invites.shortlink" not in source
    assert "shorten_invite_link" not in source


def test_json_passes_the_daemon_short_link_through(monkeypatch, tmp_path: Path) -> None:
    result = _invoke(monkeypatch, tmp_path, _daemon_result(DAEMON_SHORT, None))

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["link"] == _invite_result()["link"]
    assert payload["shortLinkReason"] is None
    assert payload["short"] == DAEMON_SHORT
    assert "short_link_unavailable" not in (result.stderr or "")


def test_json_passes_the_daemon_reason_through_and_stderr_names_it(
    monkeypatch, tmp_path: Path
) -> None:
    result = _invoke(monkeypatch, tmp_path, _daemon_result(None, "SHORT_LINK_TIMEOUT"))

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["short"] is None
    assert payload["shortLinkReason"] == "SHORT_LINK_TIMEOUT"
    assert "SHORT_LINK_TIMEOUT" in (result.stderr or "")
    assert "SHORT_LINK_NOT_LOGGED_IN" not in (result.stderr or "")


def test_not_logged_in_is_reported_on_stderr(monkeypatch, tmp_path: Path) -> None:
    result = _invoke(monkeypatch, tmp_path, _daemon_result(None, "SHORT_LINK_NOT_LOGGED_IN"))

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["shortLinkReason"] == "SHORT_LINK_NOT_LOGGED_IN"
    assert "SHORT_LINK_NOT_LOGGED_IN" in (result.stderr or "")
    assert "short_link_unavailable" in (result.stderr or "")


def test_human_output_puts_the_daemon_short_link_first(monkeypatch, tmp_path: Path) -> None:
    result = _invoke(
        monkeypatch, tmp_path, _daemon_result(DAEMON_SHORT, None), json_output=False
    )

    assert result.exit_code == 0, result.output
    assert result.stdout.startswith(DAEMON_SHORT + "\n")
    assert f"长链：{_invite_result()['link']}" in result.stdout


_SCRIPT = """
import json, sys

report = {"login_opens": [], "inet_connects": []}

def hook(event, args):
    if event == "open" and args and isinstance(args[0], (str, bytes)):
        path = args[0].decode() if isinstance(args[0], bytes) else args[0]
        if path.endswith("secrets/login.json"):
            report["login_opens"].append(path)
    elif event == "socket.connect" and len(args) > 1 and isinstance(args[1], tuple):
        report["inet_connects"].append([str(part) for part in args[1]])

sys.addaudithook(hook)

import mobe.daemon
from mobe.daemon import NetworkProfile
from mobe.cli.commands.common import support as cli_support
from mobe.cli.runtime import entry as cli

profile = NetworkProfile(org="acme", issuer=@ISSUER@, client_id="mobe")
mobe.daemon.resolve_profile = lambda **_kw: (profile, "test")
cli_support._daemon_request = lambda *_a, **_k: @RESULT@
report["flow_before"] = "mobe.core.app.login.flow" in sys.modules
sys.argv = ["mobe", "org", "invite", "group-acme", "--user", "bob", "--json"]
code = 0
try:
    cli.app()
except SystemExit as stop:
    code = stop.code
report["flow_after"] = "mobe.core.app.login.flow" in sys.modules
sys.stderr.write("TRIPWIRE " + json.dumps(report) + "\\n")
sys.exit(code)
"""


def test_the_invite_process_never_touches_the_login_or_the_network(tmp_path: Path) -> None:
    with MintingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        script = textwrap.dedent(
            _SCRIPT.replace("@ISSUER@", repr(issuer.issuer)).replace(
                "@RESULT@", repr(_daemon_result(DAEMON_SHORT, None))
            )
        )
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path),
            "MOBE_HOME": str(home),
            "MOBE_OWNER": "",
            "HARNESS_STATE_DIR": str(tmp_path / "state"),
            "MOBE_SHORTLINK_ENDPOINT": j.endpoint,
            "PYTHONPATH": f"{_REPO}:{_REPO / 'src'}",
        }
        done = subprocess.run(
            [sys.executable, "-c", script],
            cwd=_REPO,
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
        )
        issuer_requests = issuer.received
        j_requests = j.posted()

    assert done.returncode == 0, done.stderr
    lines = [line for line in done.stderr.splitlines() if line.startswith("TRIPWIRE ")]
    assert len(lines) == 1, done.stderr
    report = json.loads(lines[0][len("TRIPWIRE "):])
    assert report["flow_before"] is False
    assert json.loads(done.stdout)["short"] == DAEMON_SHORT
    assert report["flow_after"] is False
    assert report["login_opens"] == []
    assert report["inet_connects"] == []
    assert issuer_requests == []
    assert j_requests == []
