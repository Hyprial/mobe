# #2884: with the default umask of Debian and Ubuntu a folder that another
# program made is group-writable for the user's own group.  The rule is the one
# of Debian's OpenSSH patch user-group-modes.patch, plus: the group is the
# user's own by name, account sources that cannot be listed are refused, and so
# is an ACL, because the group bits are then only its mask.
"""Which group-writable unit directories an install accepts."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)
from mobe.cli.commands.common import daemon_start
from mobe.cli.commands.common.root import app
from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.daemon import service as service_commands
from mobe.core.app.operations.service import ServiceConfig, ServiceManager, ServiceOwnershipError, identity
from mobe.kernel import posix_metadata_enforced
from mobe.kernel.impl.manysys.fs import account
from tests.daemon.application.composition.service.test_daemon_service import FakeSystemd

pytestmark = pytest.mark.skipif(not posix_metadata_enforced(), reason="needs Unix users and groups")

LOCAL = "passwd: files systemd  # comment\ngroup: files [SUCCESS=merge] systemd\nhosts: files dns\n"
REFUSED = "unit-directory-permissions-unsafe"


class Accounts:
    """One user with a group of the same name; the tests change single facts."""

    def __init__(self, gid: int) -> None:
        self.user = SimpleNamespace(pw_name="ana", pw_uid=os.getuid(), pw_gid=gid)
        self.group = SimpleNamespace(gr_name="ana", gr_gid=gid, gr_mem=[])
        self.users = [SimpleNamespace(pw_name="root", pw_uid=0, pw_gid=0), self.user]
        self.groups = [self.group]
        self.attributes: list[str] = ["user.note"]


@pytest.fixture
def manager(tmp_path: Path) -> ServiceManager:
    home = tmp_path / "home"
    home.mkdir()
    value = ServiceManager(
        ServiceConfig(
            executable=Path("/opt/mobe/bin/mobe"), home=home,
            mobe_home=home / ".mobe", state_dir=home / "state",
        ),
        platform="systemd", service_home=home, runner=FakeSystemd(), uid=501, username="ana",
        sleep=lambda _seconds: None,
    )
    value.unit_path.parent.mkdir(parents=True)
    value.unit_path.parent.chmod(0o775)
    return value


@pytest.fixture
def accounts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, manager: ServiceManager) -> Accounts:
    import grp
    import pwd

    known = Accounts(manager.unit_path.parent.stat().st_gid)
    switch = tmp_path / "nsswitch.conf"
    switch.write_text(LOCAL)
    monkeypatch.setattr(account, "_ACCOUNT_SOURCES", switch, raising=False)
    monkeypatch.setattr(account, "_SSSD_CONFIG", tmp_path / "sssd", raising=False)
    monkeypatch.setattr(pwd, "getpwuid", lambda _uid: known.user)
    monkeypatch.setattr(pwd, "getpwall", lambda: known.users)
    monkeypatch.setattr(grp, "getgrgid", lambda _gid: known.group)
    monkeypatch.setattr(grp, "getgrall", lambda: known.groups)
    monkeypatch.setattr(os, "listxattr", lambda _path: known.attributes, raising=False)
    return known


def _refusal(manager: ServiceManager) -> ServiceOwnershipError:
    with pytest.raises(ServiceOwnershipError) as caught:
        manager.install()
    assert not manager.unit_path.exists()
    return caught.value


@pytest.mark.parametrize("members", [[], ["ana"]])
def test_the_group_of_the_user_alone_is_accepted(manager: ServiceManager, accounts: Accounts, members: list[str]) -> None:
    accounts.group.gr_mem = members
    manager.install()
    assert manager.unit_path.is_file()
    assert manager.inspect().ownership_reason is None
    assert manager.unit_path.parent.stat().st_mode & 0o777 == 0o775


def _another_member(known: Accounts) -> None:
    known.group.gr_mem = ["ana", "ben"]


def _primary_group_of_another(known: Accounts) -> None:
    known.users.append(SimpleNamespace(pw_name="ben", pw_uid=os.getuid() + 1, pw_gid=known.group.gr_gid))


def _second_name_with_members(known: Accounts) -> None:
    known.groups.append(SimpleNamespace(gr_name="team", gr_gid=known.group.gr_gid, gr_mem=["ben"]))


def _another_name(known: Accounts) -> None:
    known.group.gr_name = "staff"


def _not_the_primary_group(known: Accounts) -> None:
    known.user.pw_gid = known.group.gr_gid + 1


def _user_not_listed(known: Accounts) -> None:
    known.users.remove(known.user)


@pytest.mark.parametrize("change", [
    _another_member, _primary_group_of_another, _second_name_with_members,
    _another_name, _not_the_primary_group, _user_not_listed,
])
def test_a_group_that_may_have_others_in_it_is_refused(manager: ServiceManager, accounts: Accounts, change) -> None:  # type: ignore[no-untyped-def]
    change(accounts)
    assert _refusal(manager).reason == REFUSED


def test_a_directory_that_anyone_can_change_is_refused(manager: ServiceManager, accounts: Accounts) -> None:
    manager.unit_path.parent.chmod(0o777)
    refusal = _refusal(manager)
    assert refusal.reason == REFUSED
    assert "permissions 777" in str(refusal)


@pytest.mark.parametrize("name", ["system.posix_acl_access", "system.posix_acl_default", "system.nfs4_acl"])
def test_an_access_list_is_refused(manager: ServiceManager, accounts: Accounts, name: str) -> None:
    accounts.attributes.append(name)
    assert _refusal(manager).reason == REFUSED


@pytest.mark.parametrize("sources", [
    "passwd: files\ngroup: files ldap\n",
    "passwd: files winbind\ngroup: files\n",
    "passwd: files\ngroup: files\ninitgroups: files ldap\n",
    "passwd: compat\ngroup: compat\n",
    "passwd: files\n",
    None,
])
def test_accounts_that_cannot_all_be_listed_are_refused(
    manager: ServiceManager, accounts: Accounts, tmp_path: Path, sources: str | None
) -> None:
    switch = tmp_path / "nsswitch.conf"
    if sources is None:
        switch.unlink()
    else:
        switch.write_text(sources)
    assert _refusal(manager).reason == REFUSED


UBUNTU_DESKTOP = "passwd: files systemd sss\ngroup: files systemd sss\nautomount:  sss\n"


@pytest.mark.parametrize("folders", [[], ["sssd"], ["sssd", "sssd/conf.d"]])
def test_sssd_that_is_installed_but_not_configured_is_accepted(
    manager: ServiceManager, accounts: Accounts, tmp_path: Path, folders: list[str]
) -> None:
    (tmp_path / "nsswitch.conf").write_text(UBUNTU_DESKTOP)
    for folder in folders:
        (tmp_path / folder).mkdir()
    manager.install()
    assert manager.unit_path.is_file()


@pytest.mark.parametrize("name", ["sssd.conf", "conf.d/company.conf"])
@pytest.mark.parametrize("database", ["passwd", "group", "initgroups"])
def test_sssd_with_a_configuration_is_refused(
    manager: ServiceManager, accounts: Accounts, tmp_path: Path, name: str, database: str
) -> None:
    lines = {"passwd": "files", "group": "files", "initgroups": "files"} | {database: "files sss"}
    (tmp_path / "nsswitch.conf").write_text("".join(f"{key}: {value}\n" for key, value in lines.items()))
    found = tmp_path / "sssd" / name
    found.parent.mkdir(parents=True)
    found.touch()
    assert _refusal(manager).reason == REFUSED


@pytest.mark.parametrize("function", ["lstat", "listdir"])
def test_an_sssd_configuration_that_cannot_be_read_is_refused(
    monkeypatch: pytest.MonkeyPatch, manager: ServiceManager, accounts: Accounts, tmp_path: Path, function: str
) -> None:
    (tmp_path / "nsswitch.conf").write_text(UBUNTU_DESKTOP)
    (tmp_path / "sssd/conf.d").mkdir(parents=True)
    real = getattr(os, function)

    def denied(path: object, *args: object, **more: object) -> object:
        if str(path).startswith(str(tmp_path / "sssd")):
            raise PermissionError(path)
        return real(path, *args, **more)

    monkeypatch.setattr(os, function, denied)
    assert _refusal(manager).reason == REFUSED


@pytest.mark.parametrize(("module", "function", "error"), [
    ("pwd", "getpwuid", KeyError()), ("grp", "getgrgid", KeyError()),
    ("pwd", "getpwall", OSError()), ("grp", "getgrall", OSError()), ("os", "listxattr", OSError()),
])
def test_an_account_lookup_that_fails_is_refused(
    monkeypatch: pytest.MonkeyPatch, manager: ServiceManager, accounts: Accounts,
    module: str, function: str, error: Exception,
) -> None:
    def fail(*_args: object) -> None:
        raise error

    monkeypatch.setattr(f"{module}.{function}", fail)
    assert _refusal(manager).reason == REFUSED


def test_the_refusal_names_the_directory_its_permissions_and_the_commands(
    manager: ServiceManager, accounts: Accounts
) -> None:
    accounts.group.gr_mem = ["ben"]
    text = str(_refusal(manager))
    assert str(manager.unit_path.parent) in text
    assert "permissions 775" in text
    assert f"`chmod go-w {manager.unit_path.parent}`" in text
    assert "`mobe init --service`" in text

    manager.unit_path.parent.chmod(0o755)
    manager.install()
    assert manager.unit_path.is_file()


def test_a_unit_file_others_may_change_stays_refused_and_is_named(manager: ServiceManager, accounts: Accounts) -> None:
    manager.install()
    manager.unit_path.chmod(0o664)
    with pytest.raises(ServiceOwnershipError) as caught:
        manager.install()
    assert caught.value.reason == "unit-permissions-unsafe"
    assert f"`chmod go-w {manager.unit_path}`" in str(caught.value)
    assert "permissions 664" in str(caught.value)


def test_the_commands_show_the_refusal_of_the_real_service_code(
    monkeypatch: pytest.MonkeyPatch, manager: ServiceManager, accounts: Accounts
) -> None:
    accounts.group.gr_mem = ["ben"]
    monkeypatch.setattr(service_commands, "_service_manager", lambda: manager)
    remedy = f"`chmod go-w {manager.unit_path.parent}`, then `mobe init --service`"

    notices: list[str] = []
    monkeypatch.setattr(daemon_start, "notice", notices.append)
    assert daemon_start._attempt_service_autoinstall(get_services()) is None
    assert len(notices) == 1
    assert remedy in notices[0]
    assert "daemon service install" not in notices[0]

    result = CliRunner().invoke(app, ["daemon", "service", "install", "--yes", "--json"])
    assert result.exit_code == 1
    error = json.loads(result.stdout)["error"]
    assert error["code"] == "SERVICE_OWNERSHIP_REFUSED"
    assert remedy in error["message"]
    assert not manager.unit_path.exists()


@pytest.mark.parametrize("reason", [REFUSED, "unit-permissions-unsafe"])
def test_a_path_that_is_gone_leaves_the_general_refusal(
    monkeypatch: pytest.MonkeyPatch, manager: ServiceManager, reason: str
) -> None:
    monkeypatch.setattr(manager, "_ownership_reason", lambda *_args, **_more: reason)
    manager.unit_path.parent.rmdir()
    refusal = _refusal(manager)
    assert refusal.reason == reason
    assert "refusing to replace unsafe service file" in str(refusal)
    assert identity.unsafe_permissions_error(manager.unit_path, reason) is None
