from __future__ import annotations
import re
from pathlib import Path
from typer.testing import CliRunner
from tests.shell.cli.org.test_cli_org import _org_ipc_env
from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)

def test_org_create_sends_display_name_and_explicit_space_id(
    monkeypatch, tmp_path: Path
) -> None:
    seen: list[dict[str, object]] = []
    space_id = "12345678-1234-4234-8234-123456789abc"

    def _record(_command: str, payload: dict[str, object]) -> dict[str, object]:
        seen.append(payload)
        return {
            "name": payload["name"],
            "org": f"group-{space_id}",
            "spaceId": space_id,
        }

    _org_ipc_env(monkeypatch, tmp_path)
    monkeypatch.setattr(_cli_support, "_daemon_request", _record)

    result = CliRunner().invoke(
        _cli_root_app,
        ["org", "create", "foo", "--space-id", space_id, "--json"],
    )

    assert result.exit_code == 0, result.stdout
    assert seen == [{"name": "foo", "spaceId": space_id}]


def test_org_group_invite_aliases_org_invite() -> None:
    """`org group invite` exposes the same contract as `org invite`.

    What is asserted: the option set (and the required-argument names) are the
    same on both paths, so a copied-then-drifted body is caught here.  What is
    NOT asserted: object identity of the callback.  The message: "reuse the same
    callable" is the construction requirement, but identity is not a checkable
    contract from a test -- the test process can hold two copies of this module
    (checked-out tree + installed package), and two copies of one source are not
    one object.  So the docstring states the property the assertions prove.
    """
    from typer.testing import CliRunner as _Runner

    direct = _Runner().invoke(_cli_root_app, ["org", "invite", "--help"])
    alias = _Runner().invoke(_cli_root_app, ["org", "group", "invite", "--help"])
    assert direct.exit_code == 0, direct.stdout
    assert alias.exit_code == 0, alias.stdout

    # The alias must expose the SAME option set as the command it aliases: a
    # copied body that later drifts shows up here as an option that exists on
    # one path only.  (Comparing whole help text would differ in the usage line,
    # which legitimately names the path.)
    def _options(text: str) -> set[str]:
        return set(re.findall(r"--[a-z][a-z0-9-]*", text))

    assert _options(direct.stdout) == _options(alias.stdout)
    assert "--json" in _options(alias.stdout)
    assert "--user" not in _options(alias.stdout)


def _login_next_steps(monkeypatch, tmp_path: Path, org_list_effect):
    """Drive the login hint helper directly: it is the only new decision point."""
    from mobe.cli.commands.login import commands as login_commands

    class _Runtime:
        def request(self, method, params, **_kwargs):
            assert method == "org.list"
            if isinstance(org_list_effect, Exception):
                raise org_list_effect
            return org_list_effect

    class _Services:
        runtime = _Runtime()

    return login_commands._organization_next_steps(_Services())


def test_login_next_steps_when_no_organization(monkeypatch, tmp_path: Path) -> None:
    """Empty list is the ONLY state that earns a hint, and the first item is fixed."""
    steps = _login_next_steps(monkeypatch, tmp_path, {"orgs": []})
    assert steps == [
        "mobe org create <name>",
        "ask an organization owner to run: mobe org invite <org>",
    ]
    assert "--user" not in steps[1]


def test_login_next_steps_silent_when_organizations_exist(
    monkeypatch, tmp_path: Path
) -> None:
    """Non-empty: silence.  A member must never be told to create a second org."""
    assert _login_next_steps(monkeypatch, tmp_path, {"orgs": [{"name": "group-a"}]}) is None


def test_login_next_steps_silent_when_the_read_failed(
    monkeypatch, tmp_path: Path
) -> None:
    """UNKNOWN is not EMPTY: a failed read must not be rendered as 'you have none'."""
    assert _login_next_steps(monkeypatch, tmp_path, RuntimeError("ipc down")) is None
    # An undocumented payload shape is also unknown, not empty.
    assert _login_next_steps(monkeypatch, tmp_path, {"unexpected": 1}) is None


def _create_name(monkeypatch, tmp_path: Path, name: str) -> str:
    seen: list[str] = []
    space_id = "12345678-1234-4234-8234-123456789abc"

    def _record(_command: str, payload: dict[str, object]) -> dict[str, object]:
        seen.append(str(payload["name"]))
        return {
            "name": payload["name"],
            "org": f"group-{space_id}",
            "spaceId": space_id,
        }

    _org_ipc_env(monkeypatch, tmp_path)
    monkeypatch.setattr(_cli_support, "_daemon_request", _record)
    result = CliRunner().invoke(
        _cli_root_app,
        ["org", "create", name, "--space-id", space_id, "--json"],
    )
    assert result.exit_code == 0, result.stdout
    return seen[-1]


def test_org_create_preserves_display_name_edges(monkeypatch, tmp_path: Path) -> None:
    for name in ("foo", "group-foo", "GROUP-foo", "group-", "Research / 根"):
        assert _create_name(monkeypatch, tmp_path, name) == name
