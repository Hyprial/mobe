import math
import sys
from pathlib import Path
import tomllib

import pytest

from mobe.core.app.terminals.supervisor import environment as environment_module
from mobe.core.app.terminals.supervisor.environment import (
    HcSocketPathTooLongError,
    build_private_hc_environment,
    terminal_user_folders,
    write_private_hc_config,
)
from mobe.kernel import hc_core_socket_path, hc_session_name


def test_private_environment_is_secret_free_and_home_scoped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    source = {
        "HOME": "/host/home",
        "PATH": "/usr/bin",
        "USER": "agent",
        "LANG": "C.UTF-8",
        "LC_CTYPE": "zh_CN.UTF-8",
        "XDG_RUNTIME_DIR": "/run/user/1000",
        "ANTHROPIC_API_KEY": "sk-secret",
        "OPENAI_API_KEY": "sk-2",
        "MOBE_TOKEN": "tok",
        "CLAUDE_CODE_OAUTH_TOKEN": "oauth",
        "AWS_SECRET_ACCESS_KEY": "aws",
    }
    monkeypatch.setattr(environment_module, "local_ipc_path_limit", lambda: None)
    private = build_private_hc_environment(home, source)

    assert private["HOME"] == "/host/home"
    assert private["PATH"] == "/usr/bin"
    assert private["LANG"] == "C.UTF-8"
    assert private["LC_CTYPE"] == "zh_CN.UTF-8"
    if sys.platform.startswith("linux"):
        assert private["XDG_RUNTIME_DIR"] == "/run/user/1000"
    else:
        assert "XDG_RUNTIME_DIR" not in private
    assert private["HC_SESSION"] == hc_session_name(home)
    assert private["HC_SOCKET"] == str(hc_core_socket_path(home))
    core_root = home / "state" / "hc" / "core"
    assert private["XDG_STATE_HOME"] == str(core_root / "state")
    assert private["XDG_CONFIG_HOME"] == str(core_root / "config")
    assert private["XDG_DATA_HOME"] == str(core_root / "data")
    assert not any(
        key.startswith(("ANTHROPIC_", "OPENAI_", "MOBE_", "CLAUDE_", "AWS_"))
        for key in private
    )


def test_private_environment_accepts_explicit_non_secret_passthrough(tmp_path: Path) -> None:
    private = build_private_hc_environment(
        tmp_path,
        {"HOME": "/host", "PATH": "/bin"},
        passthrough={"MAGPIE_URL": "http://127.0.0.1:3425", "NO_PROXY": "127.0.0.1"},
    )
    assert private["MAGPIE_URL"] == "http://127.0.0.1:3425"
    assert private["NO_PROXY"] == "127.0.0.1"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("MAGPIE_URL", "http://user:token@127.0.0.1:3425"),
        ("MAGPIE_URL", "http://127.0.0.1:3425/?token=secret"),
        ("NO_PROXY", "127.0.0.1@attacker.example"),
    ],
)
def test_passthrough_rejects_credentials_and_secret_bearing_values(
    tmp_path: Path, key: str, value: str
) -> None:
    with pytest.raises(ValueError):
        build_private_hc_environment(
            tmp_path, {"HOME": "/host", "PATH": "/bin"}, passthrough={key: value}
        )


def test_holder_socket_length_is_checked_before_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "mobe.core.app.terminals.supervisor.environment.local_ipc_path_limit",
        lambda: len(str(hc_core_socket_path(tmp_path))) + 9,
    )
    with pytest.raises(HcSocketPathTooLongError):
        build_private_hc_environment(tmp_path, {})


def test_private_config_is_written_under_secure_core_config(tmp_path: Path) -> None:
    path = write_private_hc_config(tmp_path)
    assert path == tmp_path / "state" / "hc" / "core" / "config" / "herdr-core" / "config.toml"
    import tomllib

    assert tomllib.loads(path.read_text(encoding="utf-8"))["notes"] is False


def test_private_config_waits_indefinitely_for_a_persons_draft(tmp_path: Path) -> None:
    path = write_private_hc_config(tmp_path)

    config = tomllib.loads(path.read_text(encoding="utf-8"))

    assert config["notes"] is False
    assert config["notifications"] == {"enabled": False}
    assert isinstance(config["draft_wait"], float)
    assert math.isfinite(config["draft_wait"])
    assert config["draft_wait"] > 365 * 24 * 60 * 60


_FOLDERS = {"XDG_CONFIG_HOME": ".config", "XDG_DATA_HOME": ".local/share", "XDG_STATE_HOME": ".local/state"}


@pytest.fixture
def home_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """The program's home is HOME, also when the tests run on Windows."""
    monkeypatch.setattr(environment_module, "native_profile_environment", lambda home, source: ({}, ()))


def _standard(home: Path) -> dict[str, str]:
    return {name: str(home / folder) for name, folder in _FOLDERS.items()}


@pytest.mark.usefixtures("home_by_name")
def test_terminal_folders_follow_the_users_home(tmp_path: Path) -> None:
    user = tmp_path / "user"
    host = {"HOME": str(user), "XDG_DATA_HOME": str(tmp_path / "data"), "XDG_STATE_HOME": "relative",
            "XDG_CONFIG_HOME": ""}
    expected = {**_standard(user), "XDG_DATA_HOME": str(tmp_path / "data")}

    assert terminal_user_folders({"HOME": str(user)}, tmp_path / "mobe", host) == expected
    assert terminal_user_folders({}, tmp_path / "mobe", host) == expected


@pytest.mark.usefixtures("home_by_name")
def test_terminal_folders_stay_below_a_members_private_home(tmp_path: Path) -> None:
    private = tmp_path / "agent" / "state" / "agy" / "editor"
    host = {"HOME": str(tmp_path / "user"), "XDG_DATA_HOME": str(tmp_path / "data")}

    folders = terminal_user_folders({"HOME": str(private)}, tmp_path / "mobe", host)

    assert folders == _standard(private)
    assert not private.exists()


@pytest.mark.usefixtures("home_by_name")
@pytest.mark.parametrize("value", ["", "relative/folder"], ids=["empty", "relative"])
def test_terminal_folders_replace_values_that_name_no_folder(tmp_path: Path, value: str) -> None:
    environment = {"HOME": str(tmp_path), **dict.fromkeys(_FOLDERS, value)}

    assert terminal_user_folders(environment, tmp_path / "mobe", {"HOME": str(tmp_path)}) == _standard(tmp_path)


@pytest.mark.usefixtures("home_by_name")
def test_terminal_folders_keep_values_already_given(tmp_path: Path) -> None:
    given = {name: str(tmp_path / "own" / name) for name in _FOLDERS}

    assert terminal_user_folders({"HOME": str(tmp_path), **given}, tmp_path / "mobe", {"HOME": str(tmp_path)}) == {}


@pytest.mark.usefixtures("home_by_name")
@pytest.mark.parametrize("copied", [False, True], ids=["daemon-only", "copied-to-terminal"])
def test_terminal_folders_never_name_an_hc_core(tmp_path: Path, copied: bool) -> None:
    user = tmp_path / "user"
    host = build_private_hc_environment(Path("/other"), {"HOME": str(user), "PATH": "/bin"})
    environment = {"HOME": str(user), **({name: host[name] for name in _FOLDERS} if copied else {})}

    assert terminal_user_folders(environment, tmp_path / "mobe", host) == _standard(user)


def test_terminal_folders_use_the_windows_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile = tmp_path / "mobe"
    monkeypatch.setattr(environment_module, "native_profile_environment",
                        lambda home, source: ({"USERPROFILE": str(profile)}, ()))
    host = {"USERPROFILE": str(tmp_path / "user"), "HOME": str(tmp_path / "shell")}

    assert terminal_user_folders({}, profile, host) == _standard(profile)
    assert terminal_user_folders({"USERPROFILE": str(tmp_path / "user")}, profile, host) == _standard(tmp_path / "user")
